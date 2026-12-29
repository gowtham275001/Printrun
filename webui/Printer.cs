using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.Components;

namespace Stinger;

/// <summary>The connection to the Python engine, and the last state it sent.</summary>
public class Printer(NavigationManager navigation)
{
    static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);

    const int MaxLog = 400;
    const int MaxHistory = 1800;

    ClientWebSocket? socket;
    readonly SemaphoreSlim sending = new(1);
    readonly HttpClient http = new() { BaseAddress = new Uri(navigation.BaseUri) };

    public PrinterState State { get; private set; } = new();
    public string StateText { get; private set; } = "{}";
    public Settings Settings { get; private set; } = new();
    public PortInfo[] Ports { get; private set; } = [];
    public Files Files { get; private set; } = new([], []);
    public List<double[]> History { get; } = [];
    public int HistoryVersion { get; private set; }
    public List<string[]> Log { get; } = [];
    public List<Alert> Alerts { get; } = [];
    public int LogVersion { get; private set; }
    public bool Linked { get; private set; }
    public int? JobId { get; private set; }
    public string? Loading { get; private set; }
    public Question? Question { get; private set; }

    /// <summary>What is typed in the custom G-code tab.</summary>
    public string Script { get; set; } = "";

    public event Action? Changed;
    public event Action? SettingsChanged;
    public event Action? JobChanged;

    public bool Online => State.Connection == "online";
    public bool Printing => State.Job?.State is "printing" or "stopping";
    public bool Paused => State.Job?.State == "paused";
    /// <summary>Whether it's fine to move things by hand.</summary>
    public bool Manual => Online && !Printing;
    public bool Hot => State.Temps.Hotend[0] >= Settings.Min_extrude_temp;

    public async Task Run()
    {
        var uri = new UriBuilder(navigation.BaseUri) { Scheme = "ws", Path = "/ws" }.Uri;
        while (true)
        {
            try
            {
                using var next = new ClientWebSocket();
                await next.ConnectAsync(uri, default);
                socket = next;
                Linked = true;
                await Receive(next);
            }
            catch (Exception e) when (e is WebSocketException or InvalidOperationException) { }
            socket = null;
            Linked = false;
            Changed?.Invoke();
            await Task.Delay(1000);
        }
    }

    async Task Receive(ClientWebSocket from)
    {
        var buffer = new byte[1 << 16];
        using var message = new MemoryStream();
        while (true)
        {
            var part = await from.ReceiveAsync(buffer, default);
            if (part.MessageType == WebSocketMessageType.Close) return;
            message.Write(buffer, 0, part.Count);
            if (!part.EndOfMessage) continue;
            var text = Encoding.UTF8.GetString(message.GetBuffer(), 0, (int)message.Length);
            message.SetLength(0);
            Handle(text);
        }
    }

    void Handle(string text)
    {
        using var document = JsonDocument.Parse(text);
        var data = document.RootElement.GetProperty("data");
        switch (document.RootElement.GetProperty("type").GetString())
        {
            case "state":
                StateText = data.GetRawText();
                State = data.Deserialize<PrinterState>(Json)!;
                break;
            case "settings":
                Settings = data.Deserialize<Settings>(Json)!;
                SettingsChanged?.Invoke();
                break;
            case "ports":
                Ports = data.Deserialize<PortInfo[]>(Json)!;
                break;
            case "files":
                Files = data.Deserialize<Files>(Json)!;
                break;
            case "history":
                History.Clear();
                History.AddRange(data.Deserialize<double[][]>(Json)!);
                HistoryVersion++;
                break;
            case "temp":
                History.Add(data.Deserialize<double[]>(Json)!);
                if (History.Count > MaxHistory) History.RemoveAt(0);
                HistoryVersion++;
                break;
            case "log":
                Log.AddRange(data.Deserialize<string[][]>(Json)!);
                if (Log.Count > MaxLog) Log.RemoveRange(0, Log.Count - MaxLog);
                LogVersion++;
                break;
            case "job":
                JobId = data.Deserialize<int?>(Json);
                JobChanged?.Invoke();
                break;
            case "loading":
                Loading = data.GetString();
                break;
            case "alert":
                Show(data.Deserialize<Alert>(Json)!);
                break;
        }
        Changed?.Invoke();
    }

    /// <summary>Ask the engine to do something, e.g. Do("jog", new { axis = "X", distance = 10 }).</summary>
    public async Task Do(string action, object? arguments = null)
    {
        var message = arguments as JsonObject
            ?? JsonSerializer.SerializeToNode(arguments ?? new { }, Json)!.AsObject();
        message["do"] = action;
        if (socket is not { State: WebSocketState.Open } open)
        {
            Say("Not connected to Print Controller's own server. Is it still running?");
            return;
        }
        await sending.WaitAsync();
        try
        {
            await open.SendAsync(Encoding.UTF8.GetBytes(message.ToJsonString()),
                                 WebSocketMessageType.Text, true, default);
        }
        catch (WebSocketException) { Say("That didn't reach the printer. Try again."); }
        finally { sending.Release(); }
    }

    public void Refresh() => Changed?.Invoke();

    public Task Save(object changes) => Do("update_settings", changes);

    public Task EditLane(int index, Action<Lane> edit)
    {
        var lanes = Settings.Lanes.Select(l => new Lane { Name = l.Name, Material = l.Material, Color = l.Color }).ToArray();
        edit(lanes[index]);
        return Save(new { lanes });
    }

    public async Task<CheckedLine[]?> CheckScript()
    {
        try
        {
            using var response = await http.PostAsync("api/check", new StringContent(Script));
            response.EnsureSuccessStatusCode();
            return JsonSerializer.Deserialize<CheckedLine[]>(await response.Content.ReadAsStringAsync(), Json);
        }
        catch (HttpRequestException) { Say("The check didn't work. Is Print Controller's own server still running?"); }
        return null;
    }

    /// <summary>Open the custom G-code as a print. Returns whether that worked.</summary>
    public async Task<bool> PreviewScript()
    {
        try
        {
            using var response = await http.PostAsync("api/upload?name=custom.gcode", new StringContent(Script));
            if (response.IsSuccessStatusCode) return true;
            using var answer = JsonDocument.Parse(await response.Content.ReadAsStringAsync());
            Say(answer.RootElement.GetProperty("error").GetString()!);
        }
        catch (HttpRequestException) { Say("The preview didn't work. Is Print Controller's own server still running?"); }
        return false;
    }

    public void Ask(string title, string text, string button, Func<Task> action)
    {
        Question = new(title, text, button, action);
        Changed?.Invoke();
    }

    public async Task Answer(bool yes)
    {
        var question = Question;
        Question = null;
        Changed?.Invoke();
        if (yes && question is not null) await question.Action();
    }

    public void Say(string text, string level = "warning") => Show(new(-Environment.TickCount, level, text));

    void Show(Alert alert)
    {
        Alerts.RemoveAll(a => a.Text == alert.Text);
        Alerts.Add(alert);
        if (Alerts.Count > 4) Alerts.RemoveAt(0);
        if (alert.Level != "error") _ = Expire(alert);
        Changed?.Invoke();
    }

    async Task Expire(Alert alert)
    {
        await Task.Delay(7000);
        Dismiss(alert);
    }

    public void Dismiss(Alert alert)
    {
        Alerts.Remove(alert);
        Changed?.Invoke();
    }

    public static string Time(double seconds)
    {
        var t = TimeSpan.FromSeconds(Math.Max(0, seconds));
        return t.TotalHours >= 1 ? $"{(int)t.TotalHours}h {t.Minutes:00}m"
             : t.TotalMinutes >= 1 ? $"{t.Minutes}m {t.Seconds:00}s" : $"{t.Seconds}s";
    }
}

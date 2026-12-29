namespace Stinger;

// What printrun/stinger/engine.py sends. Names match its JSON.

public class PrinterState
{
    public string Connection { get; set; } = "offline";
    public string? Port { get; set; }
    public string? Firmware { get; set; }
    public string? Machine { get; set; }
    public Temperatures Temps { get; set; } = new();
    public double[] Position { get; set; } = [0, 0, 0];
    public bool PositionKnown { get; set; }
    public bool Homed { get; set; }
    public double Fan { get; set; }
    public double Speed { get; set; } = 100;
    public double Flow { get; set; } = 100;
    public double[][]? Limits { get; set; }
    public bool Busy { get; set; }
    public int Queued { get; set; }
    public PromptInfo? Prompt { get; set; }
    public MmuState Mmu { get; set; } = new();
    public double?[][]? Mesh { get; set; }
    public Job? Job { get; set; }
}

public class Temperatures
{
    public double[] Hotend { get; set; } = [0, 0];
    public double[] Bed { get; set; } = [0, 0];
}

public class PromptInfo
{
    public string Text { get; set; } = "";
    public string[] Buttons { get; set; } = [];
}

public class MmuState
{
    public int? Lane { get; set; }
    public bool? Sensor { get; set; }
    public string Phase { get; set; } = "idle";
    public int? Target { get; set; }
    public string? Message { get; set; }
    public int[] Angles { get; set; } = [];
    public int? Engaged { get; set; }
    public Dictionary<string, double> Settings { get; set; } = [];
    public bool Known { get; set; }
}

public class Job
{
    public int Id { get; set; }
    public string Name { get; set; } = "";
    public string State { get; set; } = "ready";
    public int Layers { get; set; }
    public int? Layer { get; set; }
    public double Filament { get; set; }
    public int[] Lanes { get; set; } = [];
    public string[] Warnings { get; set; } = [];
    public double Elapsed { get; set; }
    public double Remaining { get; set; }
    public double Progress { get; set; }
}

public class Settings
{
    public string Name { get; set; } = "Stinger";
    public string Port { get; set; } = "";
    public int Baud { get; set; } = 115200;
    public double[] Bed { get; set; } = [250, 250, 200];
    public double[] Park { get; set; } = [0, 0];
    public string Test_dir { get; set; } = "";
    public double Xy_feedrate { get; set; } = 3000;
    public double Z_feedrate { get; set; } = 300;
    public double E_feedrate { get; set; } = 150;
    public double Min_extrude_temp { get; set; } = 170;
    public Lane[] Lanes { get; set; } = [];
    public Preset[] Presets { get; set; } = [];
}

public class Lane
{
    public string Name { get; set; } = "";
    public string Material { get; set; } = "";
    public string Color { get; set; } = "#888888";
}

public class Preset
{
    public string Name { get; set; } = "";
    public double Hotend { get; set; }
    public double Bed { get; set; }
}

public record PortInfo(string Name, string About);
public record Files(string[] Recent, string[] Tests);
public record CheckedLine(int Line, string Text, string About, string Level, string Note);
public record Alert(int Id, string Level, string Text);
public record Question(string Title, string Text, string Button, Func<Task> Action);

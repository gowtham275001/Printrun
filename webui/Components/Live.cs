using Microsoft.AspNetCore.Components;

namespace Stinger.Components;

/// <summary>A component that redraws when the printer's state changes.</summary>
public abstract class Live : ComponentBase, IDisposable
{
    [Inject] protected Printer P { get; set; } = default!;

    protected PrinterState S => P.State;

    protected override void OnInitialized() => P.Changed += Redraw;

    void Redraw() => InvokeAsync(StateHasChanged);

    public virtual void Dispose()
    {
        P.Changed -= Redraw;
        GC.SuppressFinalize(this);
    }
}

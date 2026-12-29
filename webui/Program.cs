using Microsoft.AspNetCore.Components.WebAssembly.Hosting;
using Stinger;

var builder = WebAssemblyHostBuilder.CreateDefault(args);
builder.RootComponents.Add<App>("#app");
builder.Services.AddSingleton<Printer>();
await builder.Build().RunAsync();

// Small helpers for the Blazor components

globalThis.stinger = {
  width: element => element.clientWidth,

  // Follow new lines, unless the user has scrolled up to read
  scrollDown(element, first) {
    if (!element) return;
    if (first) {
      element.following = true;
      element.addEventListener('scroll', () => {
        element.following = element.scrollHeight - element.scrollTop - element.clientHeight < 40;
      });
    }
    if (element.following) element.scrollTop = element.scrollHeight;
  },

  async upload(file) {
    try {
      const response = await fetch(`api/upload?name=${encodeURIComponent(file.name)}`, { method: 'POST', body: file });
      return response.ok ? null : (await response.json()).error;
    } catch {
      return "The file didn't reach the server.";
    }
  },

  // Returns an error message, or null
  pickFile: () => new Promise(resolve => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = '.gcode,.gco,.g,.nc';
    input.oncancel = () => resolve(null);
    input.onchange = async () => resolve(await stinger.upload(input.files[0]));
    input.click();
  }),
};

addEventListener('dragover', event => event.preventDefault());
addEventListener('drop', async event => {
  event.preventDefault();
  const file = event.dataTransfer.files[0];
  if (!file) return;
  const error = await stinger.upload(file);
  if (error) alert(error);
});

// Shapes in a drawing act as buttons from the keyboard too
addEventListener('keydown', event => {
  if (!event.target.matches?.('svg [role=button]') || ![' ', 'Enter'].includes(event.key)) return;
  event.preventDefault();
  const { shiftKey, ctrlKey } = event;
  event.target.dispatchEvent(new MouseEvent('click', { bubbles: true, shiftKey, ctrlKey }));
});

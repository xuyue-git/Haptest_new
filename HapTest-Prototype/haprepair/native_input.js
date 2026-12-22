selectors => {
  if (window.__haprepairNativeProbe) throw new Error('Native input probe already installed');
  const controls = selectors.map(selector => {
    const matches = document.querySelectorAll(selector);
    if (matches.length !== 1) throw new Error('Native input probe requires unique selectors');
    return {selector, element: matches[0]};
  });
  const fingerprint = () => JSON.stringify(controls.map(({element}) => {
    const r = element.getBoundingClientRect();
    return [element.isConnected, element.textContent, element.value, r.x, r.y, r.width, r.height];
  }));
  const before = fingerprint();
  const state = {events: [], fingerprint, before};
  state.listener = event => {
    if (event.type === 'pointerdown') {
      const receiver = controls.find(({element}) => element === event.target || element.contains(event.target));
      state.events.push({selector: receiver?.selector || null, trusted: event.isTrusted,
                         x: event.clientX, y: event.clientY});
    }
    // This measures native delivery only. Separate functional checks exercise business handlers.
    event.preventDefault();
    event.stopImmediatePropagation();
  };
  for (const type of ['pointerdown', 'pointerup', 'click'])
    window.addEventListener(type, state.listener, {capture: true, passive: false});
  window.__haprepairNativeProbe = state;
}

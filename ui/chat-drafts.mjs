// The native host retires a matching saved draft during chat.send. Never let
// a timer put that draft back while admission is waiting on the worker.
export function createDraftSaver(save, dirty) {
  let timer, revision = 0, paused = false, disposed = false;
  function cancel() {
    clearTimeout(timer);
    revision++;
  }
  function schedule(delay) {
    if (disposed) return;
    cancel();
    dirty(true);
    if (paused) return;
    const stamp = revision;
    timer = setTimeout(async () => {
      if (await save() && stamp === revision) dirty(false);
    }, delay);
  }
  return {
    schedule,
    pause() { paused = true; cancel(); },
    resume() { paused = false; schedule(0); },
    dispose() { disposed = true; cancel(); },
  };
}

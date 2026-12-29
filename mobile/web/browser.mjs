import jsQR from 'jsqr';

// No keychain in a browser. Keep only the live page's session in memory.
export function browserStorage() {
  const data = new Map();
  return {
    getItemAsync: async key => data.get(key) ?? null,
    setItemAsync: async (key, value) => { data.set(key, value); },
    deleteItemAsync: async key => { data.delete(key); },
  };
}

export function watchVisibility(phone, doc = document, win = window) {
  let active = false, timer;
  function pause() {
    if (!active) return;
    active = false;
    clearInterval(timer);
    phone.pause();
  }
  function update() {
    if (doc.hidden) return pause();
    if (active) return;
    active = true;
    phone.resume();
    timer = setInterval(phone.poll, 4000);
  }
  doc.addEventListener('visibilitychange', update);
  win.addEventListener('pagehide', pause);
  win.addEventListener('pageshow', update);
  update();
  return () => {
    doc.removeEventListener('visibilitychange', update);
    win.removeEventListener('pagehide', pause);
    win.removeEventListener('pageshow', update);
    pause();
  };
}

// Safari doesn't consistently expose BarcodeDetector. Decode the same square
// crop the user sees, locally, with no upload, camera roll or clipboard.
export function scanVideo(video, found, failed, camera = navigator.mediaDevices) {
  let closed = false, stream, timer, canvas;
  function stop() {
    closed = true;
    clearTimeout(timer);
    stream?.getTracks().forEach(track => track.stop());
    stream = undefined;
    video.srcObject = null;
    if (canvas) canvas.width = 0;
  }
  function abort() {
    if (closed) return;
    stop();
    failed();
  }
  function frame() {
    if (closed) return;
    try {
      const size = Math.min(video.videoWidth, video.videoHeight);
      if (size && video.readyState >= 2) {
        const ctx = canvas.getContext('2d', { willReadFrequently: true });
        const width = canvas.width;
        ctx.drawImage(video, (video.videoWidth - size) / 2, (video.videoHeight - size) / 2, size, size, 0, 0, width, width);
        const result = jsQR(ctx.getImageData(0, 0, width, width).data, width, width, { inversionAttempts: 'dontInvert' });
        if (result) {
          stop();
          found(result.data);
          return;
        }
      }
      timer = setTimeout(frame, 150);
    } catch { abort(); }
  }
  async function start() {
    try {
      stream = await camera.getUserMedia({ video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 } }, audio: false });
      if (closed) return stop();
      video.srcObject = stream;
      stream.getVideoTracks?.()[0]?.addEventListener('ended', abort, { once: true });
      await video.play();
      if (closed) return;
      canvas = document.createElement('canvas');
      canvas.width = canvas.height = 640;
      frame();
    } catch { abort(); }
  }
  start();
  return stop;
}

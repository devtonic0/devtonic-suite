// One origin-local pairing. The random GCM nonce doubles as the record's
// opaque revision, so even a broken CryptoKey can be unlinked by its reader.
const database = 'devtonic.suite.companion';
const pairing = 'pairing';
const maxBytes = 1024; // link.mjs only saves the validated URL and rotated session key.
const encoder = new TextEncoder();
const algorithm = (name, iv) => ({ name: 'AES-GCM', iv, additionalData: encoder.encode(name) });

// Keep WebCrypto outside the transaction: Safari can commit as soon as the
// request callback returns. Close the connection once its one transaction is
// scheduled, and only report success after commit (not request success).
function transaction(indexedDB, signal, mode, visit) {
  return new Promise((resolve, reject) => {
    if (signal.aborted) return reject();
    const open = indexedDB.open(database, 1);
    open.onerror = open.onblocked = () => reject();
    open.onupgradeneeded = () => {
      if (signal.aborted) return open.transaction.abort();
      open.result.createObjectStore(pairing);
    };
    open.onsuccess = () => {
      const db = open.result;
      try {
        if (signal.aborted) return reject();
        const tx = db.transaction(pairing, mode, { durability: 'strict' });
        signal.addEventListener('abort', () => {
          try { tx.abort(); } catch { /* already settled */ }
        }, { once: true });
        let result;
        tx.onabort = () => reject();
        tx.oncomplete = () => resolve(result);
        const store = tx.objectStore(pairing);
        const keys = store.getAllKeys(undefined, 2);
        keys.onsuccess = () => {
          try {
            if (signal.aborted || keys.result.length > 1) return tx.abort();
            const read = visit(store, keys.result[0]);
            if (read) read.onsuccess = () => {
              try { result = read.result; } catch { tx.abort(); }
            };
          } catch { tx.abort(); }
        };
      } catch { reject(); }
      finally { db.close(); }
    };
  });
}

async function requestPersistence(win) {
  // WebKit and Chromium decide silently. Don't prompt for site permissions
  // in Firefox. A denied eviction exemption is not a failed IndexedDB write.
  if (!win.navigator.userAgent.includes('AppleWebKit/')) return;
  const { storage } = win.navigator;
  if (storage?.persist && !await storage.persisted?.()) await storage.persist();
}

export function browserStorage(win = globalThis) {
  let revision, channel;
  function bus() {
    // This is only a wake-up signal. IndexedDB, not a message from a tab,
    // decides whether the original pairing is still valid.
    try { return channel ??= new win.BroadcastChannel(database); } catch { return null; }
  }
  async function access(operation) {
    const controller = new AbortController();
    let timer;
    try {
      if (!win.isSecureContext || win.location.protocol !== 'https:') throw Error();
      const timeout = new Promise((_, reject) => {
        timer = setTimeout(reject, 5000);
      });
      return await Promise.race([operation(win.indexedDB, controller.signal), timeout]);
    } catch {
      controller.abort();
      throw Error('Cannot access saved phone link.');
    } finally { clearTimeout(timer); }
  }

  // Compare and replace in the same readwrite transaction. An old tab may
  // neither erase a newer pairing nor recreate one after another tab unlinks.
  async function replace(indexedDB, signal, expected, iv, record) {
    await transaction(indexedDB, signal, 'readwrite', (store, current) => {
      if (current !== undefined) {
        if (expected === undefined || indexedDB.cmp(current, expected) !== 0) throw Error();
        store.delete(current);
      } else if (record && expected !== undefined) throw Error();
      if (record) store.add(record, iv);
    });
    revision = iv;
    try { bus()?.postMessage('changed'); } catch { /* A committed write still stands. */ }
  }

  return {
    get revision() { return revision; },
    watch(notify) { bus()?.addEventListener('message', notify); },
    ifCurrent: (expected, send) => access(async (indexedDB, signal) => {
      let matches = false;
      await transaction(indexedDB, signal, 'readonly', (_, current) => {
        matches = current !== undefined && expected !== undefined && indexedDB.cmp(current, expected) === 0;
        // Admit the frame before a competing unlink can commit, not in a
        // later promise continuation after the transaction has closed.
        if (matches) send?.();
      });
      return matches;
    }),
    getItemAsync: name => access(async (indexedDB, signal) => {
      const record = await transaction(indexedDB, signal, 'readonly', (store, current) => {
        // Preserve identity for this exact nonce across a pause and reread.
        if (current === undefined || revision === undefined || indexedDB.cmp(current, revision) !== 0) revision = current;
        if (current !== undefined) return store.get(current);
      });
      // Don't invite a scan if we already know the pairing cannot be saved.
      // Retain the revision above so explicit unlink still works without crypto.
      if (!win.crypto?.subtle) throw Error();
      if (revision === undefined) return null;
      const { wrappingKey, ciphertext } = record;
      if (!(revision instanceof ArrayBuffer) || revision.byteLength !== 12 || wrappingKey.extractable !== false ||
          wrappingKey.algorithm.length !== 256 || !(ciphertext instanceof ArrayBuffer) ||
          ciphertext.byteLength > maxBytes + 16) throw Error();
      const plain = await win.crypto.subtle.decrypt(algorithm(name, revision), wrappingKey, ciphertext);
      return new TextDecoder('utf-8', { fatal: true }).decode(plain);
    }),
    setItemAsync: (name, value) => access(async (indexedDB, signal) => {
      const expected = revision;
      if (typeof value !== 'string' || value.length > maxBytes) throw Error();
      const plain = encoder.encode(value);
      if (plain.byteLength > maxBytes) throw Error();
      const { subtle } = win.crypto;
      const wrappingKey = await subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
      const iv = win.crypto.getRandomValues(new Uint8Array(12));
      const ciphertext = await subtle.encrypt(algorithm(name, iv), wrappingKey, plain);
      await replace(indexedDB, signal, expected, iv.buffer, { wrappingKey, ciphertext });
      requestPersistence(win).catch(() => {});
    }),
    deleteItemAsync: () => access((indexedDB, signal) => replace(indexedDB, signal, revision)),
    deleteRevisionAsync: expected => access((indexedDB, signal) => replace(indexedDB, signal, expected)),
  };
}

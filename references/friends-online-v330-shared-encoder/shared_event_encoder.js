const elsSharedEventEncoder = (() => {
  const offset = 0x680b50;
  const original = "48895c2408574883ec20488b";
  const listeners = new Set();
  let address = null, installedPrefix = null, hook = null, activeCalls = 0;

  function prefix(entry) {
    const bytes = new Uint8Array(entry.readByteArray(original.length / 2));
    return Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
  }

  function verify(base) {
    const entry = base.add(offset);
    const actual = prefix(entry);
    if (hook === null ? actual !== original : !entry.equals(address) || actual !== installedPrefix)
      throw Error("Shared event encoder identity 0x680B50: " + actual);
    return entry;
  }

  function detachIfIdle() {
    if (listeners.size !== 0 || activeCalls !== 0 || hook === null) return;
    hook.detach();
    hook = null;
    address = null;
    installedPrefix = null;
    Interceptor.flush();
  }

  return {
    verify,
    attach(base, callbacks) {
      const entry = verify(base);
      if (hook === null) {
        hook = Interceptor.attach(entry, {
          onEnter(args) {
            // Each subscriber borrows its own event state until the encoder returns.
            const calls = this.elsEncoderCalls = [];
            activeCalls++;
            let failure;
            for (const listener of [...listeners]) {
              const state = {returnAddress: this.returnAddress};
              calls.push({listener, state});
              try { if (listener.onEnter) listener.onEnter.call(state, args); }
              catch (error) { if (!failure) failure = error; }
            }
            if (failure) throw failure;
          },
          onLeave(result) {
            let failure;
            try {
              for (const {listener, state} of this.elsEncoderCalls.reverse()) {
                try { if (listener.onLeave) listener.onLeave.call(state, result); }
                catch (error) { if (!failure) failure = error; }
              }
            } finally {
              activeCalls--;
              detachIfIdle();
            }
            if (failure) throw failure;
          }
        });
        Interceptor.flush();
        address = entry;
        installedPrefix = prefix(entry);
      }
      listeners.add(callbacks);
      return {detach() { listeners.delete(callbacks); detachIfIdle(); }};
    }
  };
})();

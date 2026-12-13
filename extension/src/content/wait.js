(function (ns) {
  "use strict";
  function createWaiter({ observe, setTimeout: setT = setTimeout, clearTimeout: clearT = clearTimeout }) {
    function waitFor(check, timeoutMs) {
      return new Promise((resolve) => {
        let done = false;
        let stop = () => {};
        let timer = null;
        const finish = (value) => {
          if (done) return;
          done = true;
          stop();
          clearT(timer);
          resolve(value);
        };
        const probe = () => {
          try {
            const v = check();
            if (v) finish(v);
          } catch {
            finish(null);
          }
        };
        probe();
        if (done) return;
        stop = observe(probe);
        timer = setT(() => finish(check() || null), Math.max(0, timeoutMs));
      });
    }

    function settle(quietMs = 400, maxMs = 6000) {
      return new Promise((resolve) => {
        let quiet = null;
        let cap = null;
        let stop = () => {};
        const finish = (reason) => {
          stop();
          clearT(quiet);
          clearT(cap);
          resolve(reason);
        };
        const arm = () => {
          clearT(quiet);
          quiet = setT(() => finish("quiet"), quietMs);
        };
        stop = observe(arm);
        arm();
        cap = setT(() => finish("timeout"), maxMs);
      });
    }

    return { waitFor, settle };
  }

  ns.wait = Object.freeze({ createWaiter });
})((globalThis.JobwatchHelper ??= {}));

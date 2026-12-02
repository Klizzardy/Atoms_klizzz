/* Runs inside the isolated preview. Sends text-only diagnostics to its parent. */
(() => {
  const script = document.currentScript;
  const { channel, line, linesAdded, columnShift } = script.dataset;
  if (window.parent === window || !channel) return;
  const post = window.parent.postMessage.bind(window.parent);
  const documentUrl = new URL(location.href);
  let sent = 0;

  function locationOf(filename, rawLine, rawColumn) {
    if (!filename) return {};
    try {
      const url = new URL(filename, documentUrl);
      if (url.origin === documentUrl.origin && url.pathname === documentUrl.pathname) {
        const lastBridgeLine = Number(line) + Number(linesAdded);
        return {
          source: "页面 HTML",
          line: rawLine >= lastBridgeLine ? rawLine - Number(linesAdded) : 0,
          column: rawLine === lastBridgeLine ? Math.max(0, rawColumn + Number(columnShift)) : rawColumn,
        };
      }
      // Paths, query strings and fragments can contain user data. Keep only the file name.
      return {
        source: ["http:", "https:"].includes(url.protocol)
          ? url.pathname.split("/").pop()?.slice(0, 100) || "外部脚本"
          : "脚本",
        line: rawLine,
        column: rawColumn,
      };
    } catch (_error) {
      return {};
    }
  }

  function report(kind, message, location = {}) {
    if (sent >= 80 || typeof message !== "string" || !message.trim()) return;
    sent += 1;
    post({ type: "atmos:preview-error", channel, kind, message: message.slice(0, 600), ...location }, "*");
  }

  window.addEventListener("error", (event) => {
    if (typeof event.message === "string") {
      report("runtime", event.message, locationOf(event.filename, event.lineno, event.colno));
    } else if (event.target?.tagName === "SCRIPT") {
      report("resource", "脚本加载失败", locationOf(event.target.src, 0, 0));
    }
  }, true);

  window.addEventListener("unhandledrejection", (event) => {
    const reason = event.reason;
    const message = typeof reason === "string" ? reason
      : typeof reason?.message === "string" ? reason.message : "Promise 被拒绝且未处理";
    report("promise", message);
  });
})();

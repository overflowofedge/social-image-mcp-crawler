// Hands the login of one site over to the local collector. The collector's
// own "从我的浏览器同步" cannot read the cookie file of a browser that is
// running; the browser's cookie API can, and does not depend on how the
// browser seals its cookie file.
const DEFAULT_APP = "http://127.0.0.1:8765";
const siteInput = document.getElementById("site");
const appInput = document.getElementById("app");
const otherTab = document.getElementById("other_tab");
const connectionLine = document.getElementById("connection");
const syncButton = document.getElementById("sync");
const statusLine = document.getElementById("status");

function show(message, failed = false) {
  statusLine.textContent = message;
  statusLine.classList.toggle("failed", failed);
}

function webUrl(value) {
  try {
    const url = new URL(value.trim());
    return /^https?:$/.test(url.protocol) ? url : null;
  } catch {
    return null;
  }
}

// What the collector recognises its extension by: the service worker's
// requests carry no origin of their own.
const COLLECTOR_HEADERS = { "X-Collector-Extension": "1" };

async function appAddress() {
  const stored = await chrome.storage.local.get({ app: DEFAULT_APP });
  const url = collectorUrl(stored.app) || collectorUrl(DEFAULT_APP);
  appInput.value = url.href.replace(/\/$/, "");
  return url;
}

async function connect(app) {
  // Tells the collector its extension is installed, and asks what its page
  // is waiting for so the right site is filled in even when the active tab
  // is another one (or the collector's own page).
  try {
    const response = await fetch(`${app.origin}/api/extension`, { headers: COLLECTOR_HEADERS, redirect: "error" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    connectionLine.textContent = "采集器已连接";
    return await response.json();
  } catch (error) {
    connectionLine.textContent = `未连上采集器（${app.origin}）：请先打开采集器；地址不对就改上面一栏。`;
    return null;
  }
}

async function fillSite(collector, app) {
  const pending = collector && collector.pending;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  // The collector's own page is often the active tab; it is never the site.
  const tabIsSite = tab && /^https?:/i.test(tab.url || "") && !tab.url.startsWith(`${app.origin}/`);
  if (pending && pending.url) {
    siteInput.value = pending.url;
    show("采集器正在等待同步这个站点。");
    if (tabIsSite && new URL(tab.url).host !== new URL(pending.url).host) {
      otherTab.hidden = false;
      otherTab.textContent = "";
      otherTab.append("当前标签页是另一个站点：", Object.assign(document.createElement("a"), {
        href: "#", textContent: new URL(tab.url).host,
      }));
      otherTab.querySelector("a").addEventListener("click", event => {
        event.preventDefault();
        siteInput.value = tab.url;
        otherTab.hidden = true;
      });
    }
  } else if (tabIsSite) {
    siteInput.value = tab.url;
  }
}

syncButton.addEventListener("click", async () => {
  const site = webUrl(siteInput.value);
  const app = collectorUrl(appInput.value);
  if (!site) {
    show("请填写要同步的站点网址（以 http:// 或 https:// 开头）。", true);
    return;
  }
  if (!app) {
    show("采集器必须使用本机 HTTP 地址，应形如 http://127.0.0.1:8765。", true);
    return;
  }
  syncButton.disabled = true;
  try {
    // Reading a site's cookies needs the browser's blessing, asked for here
    // on the user's click, the first time for a site only (see sites.js for
    // which addresses that takes).
    const granted = await chrome.permissions.request({ origins: permissionOrigins(site) });
    if (!granted) {
      show("浏览器没有允许读取这个站点的 Cookie。请再点一次“同步到采集器”，在询问时选择“允许”。", true);
      return;
    }
    chrome.storage.local.set({ app: app.origin });
    const cookies = await chrome.cookies.getAll({ url: site.href });
    if (!cookies.length) {
      show("浏览器里没有这个站点的 Cookie：请先在这个浏览器里打开并登录该站点。", true);
      return;
    }
    const response = await fetch(`${app.origin}/api/web-login/import`, {
      method: "POST",
      redirect: "error",
      headers: { ...COLLECTOR_HEADERS, "Content-Type": "application/json" },
      body: JSON.stringify({ url: site.href, cookies }),
    });
    const data = await response.json();
    show(data.message || (response.ok ? "同步完成。" : "同步失败。"), !response.ok || data.ok === false);
  } catch (error) {
    // fetch() reports a refused connection as a TypeError; anything else is
    // the browser's own word about the request and is shown as it is.
    show(error instanceof TypeError
      ? `同步失败：连不上采集器（${app.origin}）。请确认采集器已打开。`
      : `同步失败：${error.message || error}`, true);
  } finally {
    syncButton.disabled = false;
  }
});

(async () => {
  const app = await appAddress();
  await fillSite(await connect(app), app);
})();

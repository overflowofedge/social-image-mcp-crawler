// Tells a collector that is already running that its extension is installed,
// so its page can say so before the first sync. The popup does the same each
// time it opens.
importScripts("sites.js");
const DEFAULT_APP = "http://127.0.0.1:8765";

async function announce() {
  try {
    const { app = DEFAULT_APP } = await chrome.storage.local.get({ app: DEFAULT_APP });
    const address = collectorUrl(app) || collectorUrl(DEFAULT_APP);
    await fetch(`${address.origin}/api/extension`, {
      headers: { "X-Collector-Extension": "1" }, redirect: "error",
    });
  } catch {
    // The collector is not running; nothing to announce to.
  }
}

chrome.runtime.onInstalled.addListener(announce);
chrome.runtime.onStartup.addListener(announce);

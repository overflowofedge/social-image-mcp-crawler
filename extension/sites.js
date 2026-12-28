// Which addresses the browser must let the extension read for one site.
//
// The browser checks host permission against each cookie's own address, and
// login cookies live on the registrable domain (".site.cc" while the address
// bar shows "www.site.cc"): both have to be granted for the list to include
// them. Some countries register under a second-level suffix ("site.co.uk").
const GENERIC_SECOND_LEVEL = new Set(["co", "com", "org", "net", "gov", "edu", "ac", "go", "gob", "mil", "sch",
  "or", "ne", "ad", "ed", "gr", "lg", "web", "pe", "hs", "ms", "es", "sc", "kg", "biz"]);
const TWO_PART_SUFFIXES = new Set(["uk", "jp", "au", "nz", "cn", "kr", "tw", "hk", "sg", "in", "br", "za", "il",
  "tr", "id", "my", "th", "ph", "vn", "mx", "ar", "co", "cl", "pe", "ve", "ec", "ua", "pl", "pt", "gr", "eg",
  "ng", "ke", "ma", "tz", "ug", "et", "gh", "pk", "bd", "lk", "kz", "uz"]);

function registrableDomain(hostname) {
  if (/^\d+\.\d+\.\d+\.\d+$/.test(hostname)) return hostname;
  const labels = hostname.toLowerCase().split(".").filter(Boolean);
  const three = labels.length >= 3 && TWO_PART_SUFFIXES.has(labels[labels.length - 1]) &&
    GENERIC_SECOND_LEVEL.has(labels[labels.length - 2]);
  return (three ? labels.slice(-3) : labels.slice(-2)).join(".") || hostname;
}

// What is asked for, in the terms the manifest announced. Both schemes are
// spelled out: the browser only grants what the manifest said the extension
// may ask for, and does not count "*://" as covered by its http:// and
// https:// lines. A cookie's address never carries a port, so neither do
// these, and its scheme is the cookie's own (a cookie without Secure sits at
// http:// even on an https site), hence one pair per scheme.
function permissionOrigins(site) {
  return ["https", "http"].flatMap(scheme =>
    [site.hostname, registrableDomain(site.hostname)].map(host => `${scheme}://${host}/*`))
    .filter((origin, index, all) => all.indexOf(origin) === index);
}

// Session data must only be sent to the local collector, never to a website.
// Normalize localhost to the literal loopback address covered by the manifest.
function collectorUrl(value) {
  try {
    const url = new URL(value.trim());
    if (url.protocol !== "http:" || !["127.0.0.1", "localhost"].includes(url.hostname)
        || url.username || url.password || url.pathname !== "/" || url.search || url.hash) {
      return null;
    }
    url.hostname = "127.0.0.1";
    return url;
  } catch {
    return null;
  }
}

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

// The patterns carry no port: a cookie's address never does, so a pattern
// with one would drop every cookie of a site served on another port.
function permissionOrigins(site) {
  return [...new Set([site.hostname, registrableDomain(site.hostname)].map(host => `*://${host}/*`))];
}

// Password managers (Bitwarden, LastPass, 1Password) pop up on every text field
// of the dashboard, which is an admin tool and not a login page. Each one
// honours a per-field "ignore" attribute; this tags every field, including
// those created later (dialogs, table rows), as soon as it appears.
// The login page deliberately does not load this file.
(function () {
  "use strict";
  const ATTRS = {
    "data-bwignore": "true",      // Bitwarden
    "data-lpignore": "true",      // LastPass
    "data-1p-ignore": "true",     // 1Password
    "data-form-type": "other",    // Dashlane
  };
  const SKIP_TYPES = new Set(["checkbox", "radio", "hidden", "button", "submit", "reset", "file", "range", "color"]);
  const FIELD_SELECTOR = "input, select, textarea";

  function tag(field) {
    if (field.tagName === "INPUT" && SKIP_TYPES.has((field.getAttribute("type") || "text").toLowerCase())) return;
    for (const name in ATTRS) {
      if (field.getAttribute(name) !== ATTRS[name]) field.setAttribute(name, ATTRS[name]);
    }
  }

  function tagWithin(root) {
    if (root.nodeType !== 1) return;
    if (root.matches(FIELD_SELECTOR)) tag(root);
    root.querySelectorAll(FIELD_SELECTOR).forEach(tag);
  }

  tagWithin(document.documentElement);
  new MutationObserver((mutations) => {
    for (const m of mutations) {
      if (m.type === "childList") m.addedNodes.forEach(tagWithin);
      // A field whose type changes (e.g. password <-> text toggle) is re-checked.
      else if (m.type === "attributes" && m.target.matches && m.target.matches(FIELD_SELECTOR)) tag(m.target);
    }
  }).observe(document.documentElement, {
    childList: true, subtree: true, attributes: true, attributeFilter: ["type"],
  });
})();

"use strict";
/* GAMRules: greying-rule display helper for asset rows and gallery cards.
 * Since PLAN §24 the SERVER is authoritative: assets carry a precomputed
 * "rule" ({grey, collapse}) on their row payloads (app/gam/rules.py evaluates
 * at query time), so the client no longer mirrors the matching logic and this
 * module is just that verdict's reader. */
window.GAMRules = (() => {
  /** evaluate(a) -> {grey, collapse} straight from the server-decided
   *  "rule" field; absent (no rules saved) never greys. */
  function evaluate(a) {
    if (a && a.rule) return { grey: a.rule.grey || null, collapse: !!a.rule.collapse };
    return { grey: null, collapse: false };
  }

  return { evaluate };
})();

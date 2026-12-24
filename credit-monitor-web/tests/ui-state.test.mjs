import assert from "node:assert/strict";
import test from "node:test";
import {
  readSessionJson,
  readUrlParams,
  saveScrollPosition,
  writeSessionJson,
  writeUrlParams,
} from "../lib/ui-state.ts";

function installMockWindow(initialSearch = "") {
  const store = new Map();
  let search = initialSearch;
  let pushCalls = 0;
  let replaceCalls = 0;
  const mockWindow = {
    location: {
      pathname: "/",
      get search() {
        return search;
      },
      hash: "",
    },
    scrollY: 0,
    history: {
      state: null,
      pushState(_state, _title, url) {
        pushCalls += 1;
        const idx = url.indexOf("?");
        search = idx >= 0 ? url.slice(idx) : "";
      },
      replaceState(_state, _title, url) {
        replaceCalls += 1;
        const idx = url.indexOf("?");
        search = idx >= 0 ? url.slice(idx) : "";
      },
    },
    sessionStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    },
  };
  globalThis.window = mockWindow;
  return {
    mockWindow,
    counts: () => ({ pushCalls, replaceCalls }),
  };
}

test("ui-state helpers are safe when window is undefined (SSR)", () => {
  const prev = globalThis.window;
  delete globalThis.window;
  try {
    assert.equal(readUrlParams().toString(), "");
    assert.equal(writeUrlParams({ view: "investigations" }), false);
    assert.deepEqual(readSessionJson("missing", { ok: true }), { ok: true });
    writeSessionJson("k", { a: 1 });
  } finally {
    globalThis.window = prev;
  }
});

test("writeUrlParams updates, deletes, deduplicates, and respects replace vs push", () => {
  const prev = globalThis.window;
  const { mockWindow, counts } = installMockWindow("?view=investigations&page=2");
  try {
    // No-op when nothing changes
    assert.equal(writeUrlParams({ view: "investigations" }), false);
    assert.deepEqual(counts(), { pushCalls: 0, replaceCalls: 0 });

    // Push discrete change
    assert.equal(writeUrlParams({ cik: "0000075362", page: null }), true);
    assert.equal(mockWindow.location.search, "?view=investigations&cik=0000075362");
    assert.deepEqual(counts(), { pushCalls: 1, replaceCalls: 0 });

    // Replace search filter
    assert.equal(writeUrlParams({ company: "PACCAR" }, { replace: true }), true);
    assert.equal(mockWindow.location.search, "?view=investigations&cik=0000075362&company=PACCAR");
    assert.deepEqual(counts(), { pushCalls: 1, replaceCalls: 1 });
  } finally {
    globalThis.window = prev;
  }
});

test("sessionStorage and scroll position helpers round-trip JSON safely", () => {
  const prev = globalThis.window;
  const { mockWindow } = installMockWindow("");
  try {
    writeSessionJson("fs:inv:tech-details", { 12: true });
    assert.deepEqual(readSessionJson("fs:inv:tech-details", {}), { 12: true });

    writeSessionJson("fs:inv:tech-details", null);
    assert.deepEqual(readSessionJson("fs:inv:tech-details", {}), {});

    mockWindow.scrollY = 342.7;
    saveScrollPosition("fs:inv:scroll");
    assert.equal(readSessionJson("fs:inv:scroll", 0), 343);
  } finally {
    globalThis.window = prev;
  }
});

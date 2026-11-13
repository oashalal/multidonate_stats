"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// app.js is a browser script. Load it into a sandbox with an inert DOM stub so the
// pure render helpers can be exercised without a browser.
function inertNode() {
  const target = function () {};
  return new Proxy(target, {
    get(_obj, prop) {
      if (prop === Symbol.toPrimitive) return () => "";
      if (prop === "then") return undefined;
      return inertNode();
    },
    set() { return true; },
    apply() { return inertNode(); },
  });
}

function loadApp() {
  const source = fs.readFileSync(
    path.join(__dirname, "../../app/web/static/app.js"),
    "utf8",
  );
  const sandbox = {
    document: { querySelector: () => inertNode(), querySelectorAll: () => [] },
    window: { matchMedia: () => ({ matches: false }) },
    fetch: () => Promise.reject(new Error("offline")),
    setTimeout,
    clearTimeout,
    console,
  };
  vm.createContext(sandbox);
  vm.runInContext(source, sandbox, { filename: "app.js" });
  return sandbox;
}

test("clicking a dynamically rendered word-search message player link opens the profile", async () => {
  const app = loadApp();
  const calls = [];
  app.showPage = page => calls.push(["showPage", page]);
  app.loadPlayers = () => {
    calls.push(["loadPlayers"]);
    return Promise.resolve();
  };
  app.openPlayer = login => calls.push(["openPlayer", login]);

  let clickHandler = null;
  const button = { dataset: { player: "alpha" } };
  const container = {
    addEventListener(eventName, handler) {
      assert.equal(eventName, "click");
      clickHandler = handler;
    },
    contains(node) {
      return node === button;
    },
  };

  app.bindChatWordMessageLinks(container);
  assert.equal(typeof clickHandler, "function", "parent should receive a delegated click handler");
  clickHandler({
    target: {
      closest(selector) {
        assert.equal(selector, "[data-player]");
        return button;
      },
    },
  });
  await Promise.resolve();

  assert.deepEqual(calls, [
    ["showPage", "players"],
    ["loadPlayers"],
    ["openPlayer", "alpha"],
  ]);
});

test("quest details are HTML-escaped exactly once", () => {
  const app = loadApp();
  const html = app.renderQuest({
    state: {
      active: true,
      event_type: "battle",
      title: 'Волки & <b>тролли</b>',
      territory: 'Лес "тёмный"',
    },
    history: [],
  });

  assert.ok(html.includes("Волки &amp; &lt;b&gt;тролли&lt;/b&gt;"), html);
  assert.ok(html.includes("Лес &quot;тёмный&quot;"), html);
  assert.ok(!html.includes("&amp;amp;"), "value must not be escaped twice");
  assert.ok(!html.includes("&amp;lt;"), "value must not be escaped twice");
  assert.ok(!html.includes("<b>тролли"), "raw markup must never reach the page");
});

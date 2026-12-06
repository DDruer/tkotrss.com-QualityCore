const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const appFiles = [
  path.resolve(__dirname, "../../web/app.js"),
  path.resolve(__dirname, "../app/app.js")
];

function loadApp(sourcePath, savedState) {
  const storage = {
    getItem: () => savedState,
    setItem: () => {}
  };
  const context = {
    console: { warn() {}, error() {} },
    document: { addEventListener() {} },
    localStorage: storage,
    structuredClone
  };
  vm.createContext(context);
  const source = readFileSync(sourcePath, "utf8");
  vm.runInContext(
    `${source}\nglobalThis.testApi = { getState: () => state, getNextItemId };`,
    context
  );
  return context.testApi;
}

for (const appFile of appFiles) {
  test(`${path.basename(path.dirname(appFile))} keeps intentionally empty saved data`, () => {
    const app = loadApp(appFile, JSON.stringify({
      activeTab: "invalid-tab",
      items: []
    }));

    assert.deepEqual(JSON.parse(JSON.stringify(app.getState().items)), []);
    assert.equal(app.getState().activeTab, "pfmea");
  });

  test(`${path.basename(path.dirname(appFile))} generates unique IDs after a deletion`, () => {
    const app = loadApp(appFile, JSON.stringify({
      items: [
        { id: "PFM-101", process: "A", failureMode: "B", effect: "C", cause: "D", sev: 1, occ: 1, det: 1 },
        { id: "PFM-103", process: "E", failureMode: "F", effect: "G", cause: "H", sev: 1, occ: 1, det: 1 }
      ]
    }));

    assert.equal(app.getNextItemId(), "PFM-104");
  });

  test(`${path.basename(path.dirname(appFile))} drops invalid saved rows`, () => {
    const app = loadApp(appFile, JSON.stringify({
      items: [
        { id: "PFM-101", process: "A", failureMode: "B", effect: "C", cause: "D", sev: 11, occ: 1, det: 1 }
      ]
    }));

    assert.deepEqual(JSON.parse(JSON.stringify(app.getState().items)), []);
  });
}

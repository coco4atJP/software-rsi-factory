import test from "node:test";
import assert from "node:assert/strict";
import {mountFeedback} from "../adapters/user-feedback.mjs";

function element(tag) {
  return {
    tag, children: [], value: "", attrs: {}, handlers: {},
    append(...nodes) { this.children.push(...nodes); },
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(k, fn) { this.handlers[k] = fn; },
    remove() { this.removed = true; },
  };
}

test("the widget sends only on submission and reuses the ID on retry", async () => {
  const box = {...element("div"), ownerDocument: {createElement: element}};
  const calls = [];
  const unmount = mountFeedback(box, {
    port:"save", labels:{title:"Save", reason:"Reason", send:"Send", done:"Sent", retry:"Try again"},
    reasons:{"save-failed":"Save failed"},
    submit: async row => { calls.push({...row}); if (calls.length===1) throw new Error("offline"); },
  });
  const form = box.children[0], [select, button, status] = form.children;
  assert.deepEqual(calls, []);
  select.value = "save-failed";
  const event = {preventDefault(){}};
  await form.handlers.submit(event);
  assert.equal(status.textContent, "Try again");
  assert.equal(button.disabled, false);
  await form.handlers.submit(event);
  assert.deepEqual(calls[0], calls[1]);
  assert.deepEqual(Object.keys(calls[0]).sort(), ["id","port","reason"]);
  assert.equal(status.textContent, "Sent");
  assert.equal(select.value, "");
  unmount();
  assert.equal(form.removed, true);
});

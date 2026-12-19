import { mountTesterCapture } from "/tester-capture.mjs";
import { createObservation } from "/observation.mjs";

const { ports } = await (await fetch("/ports")).json();
const observer = createObservation({ ports });
for (const port of Object.keys(ports)) {
  observer.mountFeedback(document.getElementById("factory-port-" + port), port);
}

const signalDemo = document.getElementById("signal-demo");
const consent = document.getElementById("signal-consent");
consent.checked = false;
if (!Object.hasOwn(ports, "save")) {
  signalDemo.hidden = true; // the sample carries save-specific button labels
} else {
  consent.addEventListener("change", () => observer.setInteractionConsent(consent.checked));
  document.getElementById("signal-press").addEventListener("click", () => observer.press("save"));
  document.getElementById("signal-blocked").addEventListener("click", () => observer.blocked("save"));
}

const testerContainer = document.getElementById("tester-capture");
const testerPanel = testerContainer.closest("details");
let unmountTester;
function toggleTesterPanel() {
  if (testerPanel.open) {
    unmountTester ??= mountTesterCapture(testerContainer);
  } else {
    unmountTester?.();
    unmountTester = undefined;
  }
}
testerPanel.addEventListener("toggle", toggleTesterPanel);
toggleTesterPanel();

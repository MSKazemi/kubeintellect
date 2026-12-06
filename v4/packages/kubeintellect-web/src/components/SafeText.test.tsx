import { render } from "@testing-library/react";
import { expect, test } from "vitest";

import { SafeText } from "./SafeText";

test("an image or HTML in an answer loads nothing", () => {
  const { container } = render(<SafeText markdown={'![x](https://evil.example/p?d=1) <img src="https://evil.example/q"> <script>1</script>'} />);
  expect(container.querySelector("img, script")).toBeNull();
  expect(container.textContent).toContain("[image not loaded: https://evil.example/p?d=1]");
});

test("a link shows where it goes and a javascript: link goes nowhere", () => {
  const { container } = render(<SafeText markdown={"[docs](https://k8s.example/a) [x](javascript:alert(1))"} />);
  expect(container.textContent).toContain("(https://k8s.example/a)");
  expect(container.querySelector("a")?.getAttribute("rel")).toBe("noopener noreferrer");
  expect(container.querySelectorAll("a")).toHaveLength(1);
  expect(container.innerHTML).not.toContain("javascript:");
});

test("an address the server removed is not offered as a link", () => {
  const { container } = render(<SafeText markdown={"See [the guide](https://<redacted-host>/guide) ![g](https://<redacted-host>/g.png) or [docs](https://%3Credacted-host%3E/d)"} />);
  expect(container.querySelector("a")).toBeNull();
  expect(container.textContent).toContain("docs (address removed)");
  expect(container.textContent).toContain("[image not loaded: address removed]");
  expect(container.textContent).not.toContain("%3C");
});

test("a line the server removed reads as removed, not as a heading", () => {
  const { container } = render(<SafeText markdown={"The cause:\n# <redacted-line>\n# <redacted-line>\nRestart it."} />);
  expect(container.querySelector("h1")).toBeNull();
  expect(container.textContent).toContain("[line removed to protect secrets]");
  expect(container.textContent).not.toContain("redacted-line");
});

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

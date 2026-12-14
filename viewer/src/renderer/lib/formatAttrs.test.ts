import { describe, expect, it } from "vitest";
import { attrsForDisplay, formatAttrsJson } from "./formatAttrs";

describe("formatAttrs", () => {
  it("parses tool.input JSON strings", () => {
    const raw = { "tool.input": "{\"path\":\"a.py\"}" };
    const out = attrsForDisplay(raw);
    expect(out["tool.input"]).toEqual({ path: "a.py" });
  });

  it("unescapes plain tool.output", () => {
    const raw = { "tool.output": "line1\\nline2" };
    expect(attrsForDisplay(raw)["tool.output"]).toBe("line1\nline2");
  });

  it("pretty prints", () => {
    const s = formatAttrsJson({ "tool.input": "{\"x\":1}" });
    expect(s).toContain('"x": 1');
  });
});

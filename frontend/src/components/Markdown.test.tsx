import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { Markdown } from "./Markdown";

describe("Markdown", () => {
  it("rend une citation comme un bouton qui ouvre la source", async () => {
    const onCitation = vi.fn();
    render(<Markdown markdown={"La file est créée ici [src/queue.py:L12-L30]."} onCitation={onCitation} />);
    await userEvent.click(screen.getByRole("button", { name: /src\/queue\.py/ }));
    expect(onCitation).toHaveBeenCalledWith(expect.objectContaining({ path: "src/queue.py", first: 12, last: 30 }));
  });

  it("n'interprète pas le HTML brut et neutralise les liens dangereux", () => {
    const { container } = render(
      <Markdown markdown={'<img src=x onerror="alert(1)"><script>alert(2)</script>\n\n[clic](javascript:alert(3))'} />,
    );
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector('a[href^="javascript:"]')).toBeNull();
  });

  it("ne charge aucune image distante", () => {
    const { container } = render(<Markdown markdown={"![schéma](https://exemple.test/pixel.png)"} />);
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(/image : schéma/)).toBeInTheDocument();
  });

  it("ouvre les liens externes sans transmettre l'origine", () => {
    render(<Markdown markdown={"[doc](https://exemple.test/doc)"} />);
    const link = screen.getByRole("link", { name: "doc" });
    expect(link).toHaveAttribute("rel", expect.stringContaining("noopener"));
    expect(link).toHaveAttribute("target", "_blank");
  });

  it("met en avant une incertitude signalée par l'agent", () => {
    const { container } = render(<Markdown markdown={"> ⚠️ **Incertain** : le délai n'est pas configuré."} />);
    expect(container.querySelector("aside")).not.toBeNull();
    expect(container.querySelector("blockquote")).toBeNull();
    expect(container.textContent).not.toContain("⚠️");
  });
});

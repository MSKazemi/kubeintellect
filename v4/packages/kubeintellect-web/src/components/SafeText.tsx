import Markdown from "react-markdown";

import { plainMarkers } from "../lib/text";

/** The server replaces the host of every address it reads back; what is left leads nowhere. */
const usable = (address: unknown): address is string => typeof address === "string" && address !== "" && !/(<|%3C)redacted/i.test(address);

/**
 * Model answers carry cluster output, so they are untrusted. Raw HTML stays text, no image is ever
 * fetched, and a link says where it leads. `react-markdown` already drops `javascript:` addresses.
 */
export function SafeText({ markdown }: { markdown: string }) {
  return (
    <div className="answer">
      <Markdown
        components={{
          img: ({ src }) => <span>[image not loaded: {usable(src) ? src : "address removed"}]</span>,
          a: ({ href, children }) =>
            usable(href) ? (
              <>
                <a href={href} target="_blank" rel="noopener noreferrer">
                  {children}
                </a>{" "}
                ({href})
              </>
            ) : (
              <>{children} (address removed)</>
            ),
        }}
      >
        {plainMarkers(markdown)}
      </Markdown>
    </div>
  );
}

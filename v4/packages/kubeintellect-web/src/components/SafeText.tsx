import Markdown from "react-markdown";

/**
 * Model answers carry cluster output, so they are untrusted. Raw HTML stays text, no image is ever
 * fetched, and a link says where it leads. `react-markdown` already drops `javascript:` addresses.
 */
export function SafeText({ markdown }: { markdown: string }) {
  return (
    <div className="answer">
      <Markdown
        components={{
          img: ({ src }) => <span>[image not loaded: {typeof src === "string" && src ? src : "address removed"}]</span>,
          a: ({ href, children }) =>
            href ? (
              <>
                <a href={href} target="_blank" rel="noopener noreferrer">
                  {children}
                </a>{" "}
                ({href})
              </>
            ) : (
              <>{children}</>
            ),
        }}
      >
        {markdown}
      </Markdown>
    </div>
  );
}

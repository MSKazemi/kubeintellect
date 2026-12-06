/** What the server writes where it removed a whole line. As Markdown it would be a large heading. */
const REMOVED_LINE = "# <redacted-line>";

export const plainMarkers = (text: string) => text.replaceAll(REMOVED_LINE, "[line removed to protect secrets]");

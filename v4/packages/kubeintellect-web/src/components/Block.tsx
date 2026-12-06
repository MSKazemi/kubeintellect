import { type ReactNode, useId } from "react";

import type { Read } from "../lib/now";
import { clock } from "../lib/time";

/** One source, one block. A failed read keeps what was there and says it is old. */
export function Block<T>({ title, read, note, children }: { title: string; read: Read<T>; note?: string; children(data: T): ReactNode }) {
  const id = useId();
  const readAt = read.readAt ? clock(read.readAt) : "an unknown time";
  return (
    <section aria-labelledby={id} className="panel overflow-hidden">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 px-5 py-4">
        <h2 id={id} className="text-[17px] font-semibold">
          {title}
        </h2>
        {read.data !== undefined && !read.error && <span className="text-sm text-muted">Read at {readAt}</span>}
        {note && <p className="basis-full text-sm text-muted">{note}</p>}
      </div>
      {read.error && (
        <p role="status" className="border-t border-line bg-attention px-5 py-3 font-medium">
          {read.data === undefined ? `Could not be read. ${read.error}` : `Could not refresh. Showing what was read at ${readAt}. ${read.error}`}
        </p>
      )}
      {read.data !== undefined && children(read.data)}
      {read.data === undefined && !read.error && <p className="border-t border-line px-5 py-4 text-muted">Reading…</p>}
    </section>
  );
}

export const Empty = ({ children }: { children: ReactNode }) => <p className="border-t border-line px-5 py-4 text-muted">{children}</p>;

import { useState } from "react";
import { Button, Form, Input, Label, TextField } from "react-aria-components";

export function SignIn({ error, busy, onSubmit }: { error?: string; busy: boolean; onSubmit(key: string): void }) {
  const [key, setKey] = useState("");
  return (
    <main className="mx-auto flex max-w-md flex-col gap-5 px-6 py-16">
      <h1 className="text-2xl font-semibold">Sign in to KubeIntellect</h1>
      <Form
        className="flex flex-col gap-4 rounded-lg border border-line bg-surface p-6"
        onSubmit={(event) => {
          event.preventDefault();
          if (key.trim()) onSubmit(key.trim());
        }}
      >
        <TextField type="password" value={key} onChange={setKey} className="flex flex-col gap-1" autoFocus>
          <Label className="font-medium">API key</Label>
          <Input className="field" autoComplete="off" spellCheck={false} />
        </TextField>
        {error && (
          <p role="alert" className="text-critical">
            {error}
          </p>
        )}
        <Button type="submit" className="button-primary" isDisabled={busy || !key.trim()}>
          Sign in
        </Button>
        <p className="text-sm text-muted">The key stays in this browser tab and is sent only to this server.</p>
      </Form>
    </main>
  );
}

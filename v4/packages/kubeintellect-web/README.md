# KubeIntellect web console

Read-only browser screens for KubeIntellect. The build is written into the server package
(`../kubeintellect-server/app/web_dist/`, not committed) and served under `/ui/` when
`WEB_CONSOLE_ENABLED=true`. See [the user page](../../docs/web-console.md).

```bash
npm ci
npm run dev      # http://localhost:5173/ui/ — /v1 and /healthz are proxied to localhost:8000
npm run lint
npm test
npm run build
npm run e2e      # browser tests; starts its own server with test data
```

Rules the screens follow:

- Never claim more than the server knows. An unreadable or empty source is not "all clear".
- Text from the cluster or the model is untrusted: no raw HTML, no images.
- The API key is kept in `sessionStorage` only.

TypeScript is held at `~6.0.3`: `typescript-eslint` 8.74.0 requires TypeScript below 6.1.0.

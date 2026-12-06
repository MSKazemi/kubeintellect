import { QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "react-aria-components";
import { BrowserRouter, NavLink, Route, Routes } from "react-router";

import { createQueryClient } from "./api/queryClient";
import { AuthGate, useAuth } from "./auth/AuthGate";
import { Now } from "./screens/Now";

const tab = ({ isActive }: { isActive: boolean }) =>
  `inline-flex min-h-11 items-center rounded-md px-4 ${isActive ? "bg-ink-soft text-white" : "text-on-ink"}`;

function Header() {
  const auth = useAuth();
  return (
    <header className="flex flex-wrap items-center gap-x-7 gap-y-2 bg-ink px-6 py-2 text-white">
      <span className="text-[17px] font-semibold">KubeIntellect</span>
      <nav aria-label="Main" className="flex flex-1 flex-wrap gap-1">
        <NavLink to="/" end className={tab}>
          Now
        </NavLink>
        <NavLink to="/investigations" className={tab}>
          Investigation
        </NavLink>
      </nav>
      <span className="text-sm text-on-ink">{auth.open ? "Not signed in" : `Signed in as ${auth.role}`}</span>
      {!auth.open && (
        <Button className="min-h-11 cursor-pointer rounded-md border border-on-ink px-4 text-sm" onPress={auth.signOut}>
          Sign out
        </Button>
      )}
    </header>
  );
}

const Soon = ({ title }: { title: string }) => (
  <main className="mx-auto max-w-5xl px-6 py-8">
    <h1 className="text-3xl font-semibold">{title}</h1>
  </main>
);

export function App() {
  const [queryClient] = useState(createQueryClient);
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter basename="/ui">
        <AuthGate>
          <Header />
          <Routes>
            <Route path="/" element={<Now />} />
            <Route path="/investigations" element={<Soon title="Investigation" />} />
            <Route path="/investigations/:sessionId" element={<Soon title="Investigation" />} />
            <Route path="*" element={<Soon title="No such page" />} />
          </Routes>
        </AuthGate>
      </BrowserRouter>
    </QueryClientProvider>
  );
}

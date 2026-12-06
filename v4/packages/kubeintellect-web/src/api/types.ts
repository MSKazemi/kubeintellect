/** Shapes of the `/v1` answers the console reads. Only the fields it uses. */

export interface WhoAmI {
  role: string;
}

export interface Finding {
  id: string;
  playbook: string;
  namespace: string;
  object: string;
  severity: string;
  first_seen: number;
  fired_at: number;
  evidence: string;
  eta_minutes?: number | null;
}

export interface FindingsResponse {
  sensorium: string;
  gap_count: number;
  gaps: string[];
  findings: Finding[];
  streams: { name: string; connected: boolean }[];
  queue: { shed_total: number };
  predictive?: string;
  promql?: string;
}

export interface Investigation {
  at: number;
  namespace: string;
  summary: string;
  outcome: string | null;
  verified: boolean | null;
  session_id: string | null;
}

export interface RollbackPoint {
  at: number;
  rollback_id: string;
  command: string;
  restorable: boolean | null;
  capture_notes: string[];
}

export interface Digest {
  degraded_reasons: string[];
  auto_investigations: Investigation[];
  rollback_points: RollbackPoint[];
}

export interface Health {
  recorder?: { enabled: boolean; state: string; lost_while_down?: number };
  memory?: { enabled: boolean; healthy?: boolean; state: string };
}

export interface StoredAnswer {
  status: "answered" | "no_answer" | "awaiting_approval" | "unfinished";
  question?: string | null;
  answer?: string | null;
  redaction_changed?: boolean;
}

export interface Postmortem {
  root_cause?: string | null;
  worked?: string[];
  recorder_available?: boolean;
  enrichment_failed?: string[];
}

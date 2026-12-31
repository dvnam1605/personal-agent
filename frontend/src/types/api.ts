/**
 * Canonical frontend types strictly reflecting FastAPI backend Pydantic models.
 */

export interface QueryRouteInfo {
  route_type: string;
  target_agent?: string | null;
  target_workflow_id?: string | null;
  reason_code?: string | null;
  domains: string[];
  confidence: number;
}

export interface QueryResult {
  run_id: string;
  status:
    | 'completed'
    | 'needs_approval'
    | 'clarification_needed'
    | 'blocked'
    | 'casual_response'
    | 'rejected'
    | 'routed'
    | 'failed'
    | 'processing'
    | (string & {});
  message: string;
  route: QueryRouteInfo;
  data: Record<string, any>;
  approval_id?: string | null;
}

export interface QueryRequest {
  query: string;
}

/* Approval Plane */
export type RiskLevel = 'SAFE' | 'SENSITIVE' | 'DESTRUCTIVE' | string;

export interface ProposedAction {
  action_type: string;
  description: string;
  tool_name?: string | null;
  parameters: Record<string, any>;
  risk_level: RiskLevel;
  requires_approval?: boolean;
}

export interface ApprovalRequestResponse {
  id: string;
  run_id: string;
  action_type: string;
  description: string;
  target?: string | null;
  important_arguments: Record<string, any>;
  tool_name?: string | null;
  risk_level: RiskLevel;
  status: 'pending' | 'approved' | 'rejected' | 'expired';
  expires_at?: string | null;
  created_at: string;
  approved?: boolean | null;
  approver_id?: string | null;
  reason?: string | null;
}

export interface ApproveRequestBody {
  reason?: string | null;
  execute?: boolean;
}

export interface ApproveResponse {
  approval_id: string;
  status: string;
  outcome: string;
  approved: boolean;
  token?: string | null;
  executed: boolean;
  execution?: Record<string, any> | null;
  error?: string | null;
}

export interface DenyRequestBody {
  reason?: string | null;
  outcome?: 'rejected' | 'cancelled' | 'unavailable';
}

export interface DenyResponse {
  approval_id: string;
  status: string;
  outcome: string;
  approved: boolean;
  reason?: string | null;
}

export interface ExecuteApprovalBody {
  token: string;
}

/* Question Plane (Clarification) */
export interface UserQuestionOption {
  label: string;
  description?: string | null;
}

export interface UserQuestionItem {
  id: string;
  question: string;
  detail?: string | null;
  options?: UserQuestionOption[] | null;
  multi_select: boolean;
  intent?: 'plan-review' | null;
}

export interface UserQuestionAnswer {
  question_id: string;
  selected_options: string[];
  free_text?: string | null;
}

export interface AnswerQuestionRequestBody {
  answers: UserQuestionAnswer[];
  expected_version: number;
}

export interface AnswerQuestionResponse {
  question_id: string;
  status: string;
  answered_by: string;
  answers: Record<string, any>[];
  version: number;
}

/* Google Workspace Integration */
export interface GoogleIntegrationStatus {
  connected: boolean;
  healthy: boolean;
  email?: string | null;
  scopes: string[];
  missing_scopes: string[];
  access_token_expires_at?: string | null;
  revoked_at?: string | null;
}

export interface GoogleDisconnectResponse {
  disconnected: boolean;
}

export interface GoogleStartResponse {
  authorization_url: string;
}

/* Proactive notifications */
export type NotificationKind = 'morning_briefing' | 'meeting_prep' | string;

export interface NotificationItem {
  id: string;
  kind: NotificationKind;
  title: string;
  body: string;
  data: Record<string, unknown>;
  created_at: string;
  read_at: string | null;
}

export interface NotificationListResponse {
  items: NotificationItem[];
  unread_count: number;
}

export interface NotificationReadResponse {
  updated: number;
}

/* Google Tasks */
export interface TaskItem {
  id: string;
  title: string;
  notes: string | null;
  status: string;
  due: string | null;
  completed_at: string | null;
  web_link: string | null;
}

export interface TaskProposalRequest {
  action: 'create' | 'complete';
  title?: string;
  due?: string | null;
  task_id?: string;
}

export interface TaskProposalResponse {
  approval_id: string;
  description: string;
}

/* Voice input */
export interface SpeechStatus {
  available: boolean;
}

export interface Transcript {
  text: string;
  seconds: number;
}

/* Recordings */
export interface RecordingSummary {
  id: string;
  title: string;
  recorded_at: string;
  status: 'uploading' | 'queued' | 'processing' | 'done' | 'failed';
  percent: number;
  step: string | null;
  error: string | null;
  seconds: number | null;
}

export interface RecordingTurn {
  start: number;
  end: number;
  speaker: number;
  text: string;
}

export interface RecordingDetail extends RecordingSummary {
  has_audio: boolean;
  can_process: boolean;
  separated: boolean;
  speakers_wanted: number;
  turns: RecordingTurn[];
  /** Speaker number → shown name ("Người 1" until the user names them). */
  speakers: Record<string, string>;
  summary: {
    summary: string;
    decisions: string[];
    action_items: { task: string; owner: string; due: string }[];
  } | null;
  summary_stale: boolean;
}

export interface RecordingList {
  available: boolean;
  max_minutes: number;
  max_bytes: number;
  audio_retention_days: number;
  items: RecordingSummary[];
}

export type RecordingReportKind = 'meeting_minutes' | 'conversation_report';

/* Telegram channel */
export interface TelegramStatus {
  enabled: boolean;
  linked: boolean;
  bot_username: string | null;
}

export interface TelegramLinkCode {
  code: string;
  expires_at: string;
  bot_username: string | null;
}

/* Long-term memory (what the assistant remembers about the user) */
export interface MemoryView {
  id: string;
  memory_type: 'preference' | 'fact' | string;
  content: string;
  category: string | null;
}

/* Health & Diagnostics */
export interface HealthResponse {
  status: string;
  app: string;
  version: string;
  environment: string;
}

export interface ReadinessResponse {
  status: string;
  checks: {
    database: { status: string };
    redis: { status: string };
    configuration: { status: string };
    models?: { status: string };
  };
}

/* Domain Data Payloads from QueryResult.data */
export interface CalendarEventDateTime {
  dateTime?: string;
  date?: string;
}

export interface CalendarEvent {
  id: string;
  summary: string;
  when: string;
  start?: CalendarEventDateTime;
  end?: CalendarEventDateTime;
  location?: string | null;
  html_link?: string | null;
}

export interface CalendarDataPayload {
  window?: { start: string; end: string };
  events?: CalendarEvent[];
  count?: number;
  proposal?: ProposedAction;
}

export interface GmailMessage {
  id: string;
  thread_id?: string;
  subject: string;
  from: string;
  from_email?: string | null;
  when: string;
  snippet: string;
  unread: boolean;
}

export interface GmailDataPayload {
  query?: string;
  messages?: GmailMessage[];
  count?: number;
}

export interface RAGCitation {
  document_id: string;
  title: string;
  source_type: string;
  source_uri?: string;
  chunk_id: string;
  parent_id?: string;
  section_title?: string;
  page_number?: number;
  score?: number;
  text: string;
}

export interface RAGDataPayload {
  citations?: RAGCitation[];
  sufficiency?: 'SUFFICIENT' | 'PARTIAL' | 'INSUFFICIENT' | string;
}

export interface MeetingPrepDataPayload {
  meeting?: {
    id: string;
    summary: string;
    when: string;
    attendees: string[];
  };
  discussions?: string[];
  documents?: RAGCitation[];
}

export interface AppErrorEnvelope {
  error: {
    code: string;
    message: string;
    details?: Record<string, any>;
  };
}

/* Authentication */
export interface UserProfile {
  id: string;
  email: string;
  full_name?: string | null;
  is_active: boolean;
}

export interface AuthResponse {
  access_token: string;
  token_type: string;
  user: UserProfile;
}

/* Database Conversations */
export interface DBMessageItem {
  id: string;
  role: 'user' | 'assistant' | string;
  content: string;
  metadata: Record<string, any>;
  created_at: string;
}

export interface DBConversationSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface DBConversationDetail {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  messages: DBMessageItem[];
}

/* Generated documents (outline → approve → write → .docx) */
export interface DocumentOutlineSection {
  heading: string;
  purpose: string;
}

/** A column of a generated table: metadata-backed (exact) or extracted from content. */
export interface DocumentOutlineColumn {
  name: string;
  description: string;
  source: 'content' | 'doc_number' | 'doc_date' | 'title' | 'issuer' | 'doc_type' | 'signer' | string;
}

export interface GeneratedDocumentSummary {
  id: string;
  title: string;
  status: 'outline' | 'writing' | 'done' | 'failed' | 'cancelled' | string;
  template_key: string;
  kind?: 'document' | 'table' | string;
  has_docx: boolean;
  created_at?: string | null;
}

export interface GeneratedTableCell {
  value: string;
  status: 'ok' | 'meta' | 'empty' | 'cleared' | string;
  note?: string;
  citations?: number[];
}

export interface GeneratedTableRow {
  document_id: string;
  source_title: string;
  cells: GeneratedTableCell[];
  citations: number[];
  review?: {
    verdict: string;
    rounds?: number;
    issues?: { cell: string; problem: string; explanation?: string }[];
    cleared?: { cell: string; value: string; reason?: string }[];
  };
}

export interface SectionReviewIssue {
  sentence: string;
  problem: 'unsupported' | 'contradiction' | 'wrong_citation' | 'off_topic' | string;
  explanation?: string;
}

/** Outcome of the automatic check of a section against its cited sources. */
export interface SectionReview {
  verdict: 'ok' | 'revised' | 'trimmed' | 'skipped' | string;
  issues: SectionReviewIssue[];
  removed_sentences: string[];
  rounds: number;
}

export interface GeneratedDocumentSection {
  heading: string;
  text: string;
  status: string;
  citation_numbers?: number[];
  review?: SectionReview | null;
}

export interface GeneratedDocumentView {
  id: string;
  status: GeneratedDocumentSummary['status'];
  title: string;
  template_key: string;
  outline: {
    template_key?: string;
    title?: string;
    kind?: 'document' | 'table' | string;
    sections?: DocumentOutlineSection[];
    columns?: DocumentOutlineColumn[];
    row_unit?: string;
    multi_rows?: boolean;
    source_document_ids?: string[];
    source_titles?: string[];
  };
  kind?: 'document' | 'table' | string;
  file_format?: 'docx' | 'xlsx' | string | null;
  /** Prose sections for documents; table rows (GeneratedTableRow) for tables. */
  sections: GeneratedDocumentSection[];
  citations: { number: number; title?: string; section_title?: string; page_start?: number }[];
  markdown?: string | null;
  has_docx: boolean;
  error?: string | null;
}

// Shapes returned by the shabbot/* websocket API (see custom_components/shabbot/websocket.py).

export type Part = "night" | "day" | "block";
export type OnOff = "on" | "off";

export interface Action {
  id: string;
  /** Devices this row controls. Rows saved before multi-device support have `entity_id` instead. */
  entity_ids?: string[];
  entity_id?: string;
  state: OnOff;
  brightness?: number | null;
  temperature?: number | null;
  start: string;
  end: string;
  end_state?: "on" | "off" | "leave" | null;
  label?: string | null;
  /** Baseline rows only: run once, every night, or every day of the Shabbat/Yom Tov. */
  repeat?: "once" | "night" | "day" | null;
}

/** All routines in the order the user arranged them on the Routines page. */
export const routineList = (config: Pick<Config, "routines" | "routine_order">): Routine[] => {
  const ids = [...new Set([...(config.routine_order ?? []), ...Object.keys(config.routines)])];
  return ids.map((id) => config.routines[id]).filter((r): r is Routine => !!r);
};

export const entitiesOf = (a: Pick<Action, "entity_ids" | "entity_id">): string[] =>
  a.entity_ids ?? (a.entity_id ? [a.entity_id] : []);

export interface Routine {
  id: string;
  name: string;
  part: Part;
  color?: string | null;
  description?: string | null;
  actions: Action[];
}

export interface RuleMatch {
  day_type?: string | null;
  holiday_group?: string | null;
  holiday?: string | null;
  day_in_block?: number | null;
  weekday?: number | null;
}

export interface Rule {
  id: string;
  name: string;
  part: Part;
  enabled: boolean;
  match: RuleMatch;
  routine_id: string | null;
}

/** A vacation pause: nothing runs from the start of `start` through the end of `end`. No start = from now; no end = until turned off. */
export interface Mode {
  id: string;
  name: string;
  enabled: boolean;
  start: string | null;
  end: string | null;
}

export interface Matcher {
  event_type: string;
  data?: Record<string, unknown>;
}

export interface DeviceConfig {
  protect?: boolean;
  override?: {
    detector: "none" | "event" | "flip_pattern" | "persistence";
    start?: Matcher | null;
    end?: Matcher | null;
    count?: number | null;
    window_s?: number | null;
    preset?: string | null;
  };
  override_minutes?: number;
  after_override?: "reassert" | "next_transition";
  override_group?: string[];
}

export interface Settings {
  candle_lighting_min: number;
  havdalah_mode: "degrees" | "minutes";
  havdalah_degrees: number;
  havdalah_minutes: number;
  israel: boolean;
  use_elevation: boolean;
  early_shabbat: boolean;
  early_shabbat_time: string;
  early_shabbat_after: string;
  latitude: number | null;
  longitude: number | null;
  dry_run: boolean;
  protection: boolean;
  grace_seconds: number;
  storm_max_reverts: number;
  storm_window_min: number;
  device_check_min: number;
  google_home_resume?: boolean;
  notify_service: string;
  notify_overrides: boolean;
}

export interface Config {
  settings: Settings;
  routines: Record<string, Routine>;
  /** Routine ids in the user's order (see routineList). */
  routine_order?: string[];
  rules: Rule[];
  modes: Mode[];
  assignments: Record<string, { routine_id?: string; skip?: boolean; disabled_actions?: string[] }>;
  devices: Record<string, DeviceConfig>;
  omer: OmerConfig;
  reminders: RemindersConfig;
  pronunciations: Record<string, string>;
}

export type ReminderGroup = "candle" | "candle_now" | "shkia" | "shkia_final" | "motzei" | "next_meal";
export type ReminderKind = ReminderGroup | "next_meal_now";
export interface RemindersConfig {
  enabled: boolean;
  players: string[];
  voices: OmerVoice[];
  pause_s: number;
  volume: number | null;
  lead_s: number;
  groups: Partial<Record<ReminderGroup, boolean>>;
  marks: Partial<Record<"candle" | "shkia" | "next_meal", number[]>>;
  final_min: number;
  templates: Partial<Record<ReminderKind, string>>;
}
export interface UpcomingReminder {
  kind: ReminderKind;
  block_id: string;
  at: string;
  fire_at: string;
  minutes: number;
  text: string;
}

export type Nusach = "edot_hamizrach" | "ashkenaz" | "sefard";
export interface OmerVoice {
  engine_id: string;
  language: string | null;
  voice: string | null;
}
export interface OmerConfig {
  enabled: boolean;
  nusach: Nusach;
  baomer: boolean;
  style: "full" | "count" | "simple";
  divine_name: "hashem" | "full";
  sefirah: boolean | null;
  simple_language: "en" | "he";
  last_night: boolean;
  time: string;
  players: string[];
  voices: OmerVoice[];
  pause_s: number;
  volume: number | null;
  shabbat_yomtov: "announce" | "skip";
  nights: Record<string, "announce" | "skip">;
}
export interface OmerNight {
  evening: string;
  night: number;
  time: string | null;
  error: string | null;
  shabbat: boolean;
  holiday: string | null;
  announce: boolean;
  choice: "announce" | "skip" | null;
  text: string;
}

export interface Meta {
  version: string;
  anchors: string[];
  holiday_groups: string[];
  day_types: string[];
  detectors: string[];
  default_device: Required<DeviceConfig>;
  default_omer: OmerConfig;
  default_reminders: RemindersConfig;
  reminder_templates: Record<ReminderKind, string>;
  default_pronunciations: Record<string, string>;
  location: { latitude: number; longitude: number; time_zone: string; elevation: number };
  is_admin: boolean;
}

export interface Slot {
  key: string;
  day: string;
  part: "night" | "day";
  base_date: string;
  start: string;
  end: string;
  is_shabbat: boolean;
  is_yomtov: boolean;
  holiday: string | null;
  holiday_group: string | null;
  day_in_block: number;
  block_id: string;
  title: string;
  anchors: Record<string, string>;
}

export interface Block {
  id: string;
  title: string;
  days: string[];
  start: string;
  end: string;
  /** Set when Shabbat starts early: the normal candle-lighting time. */
  normal_start: string | null;
  slots: Slot[];
}

export interface PlannedAction {
  action_id: string;
  entity_id: string;
  state: OnOff;
  attrs: Record<string, number>;
  start: string | null;
  end: string | null;
  end_state: string;
  disabled: boolean;
  error: string | null;
  next_day: boolean;
  occurrence_key: string | null;
  occurrence_title: string | null;
}

export interface Instance {
  key: string;
  part: Part;
  block_id: string;
  slot: Slot | null;
  target_title: string;
  routine_id: string | null;
  routine_name: string | null;
  color: string | null;
  source: "assignment" | "mode" | "rule" | "skipped" | "none";
  source_name: string;
  default_routine_id: string | null;
  start: string;
  end: string;
  actions: PlannedAction[];
}

export interface Plan {
  blocks: Block[];
  instances: Instance[];
}

export interface Interval {
  entity_id: string;
  start: string;
  end: string;
  state: OnOff;
  attrs: Record<string, number>;
  end_state: string;
  instance_key: string;
  routine_name: string;
  action_id: string;
}

export interface EntityStatus {
  entity_id: string;
  name: string;
  state: string | null;
  desired: Interval | null;
  in_sync: boolean;
  protected: boolean;
  override: { until: string; started: string; reason: string } | null;
  paused: string | null;
  pending_revert: boolean;
}

export interface Status {
  now: string;
  issur_melacha: boolean;
  block: { id: string; title: string; start: string; end: string } | null;
  dry_run: boolean;
  protection: boolean;
  /** Set while test mode runs (the live engine is paused). */
  simulation: { started: string; expires: string } | null;
  /** The vacation pause in effect today, if any. */
  vacation: Mode | null;
  next_boundary: string | null;
  /** The next scheduled Omer announcement, if the reminder is on. */
  omer_next: OmerNight | null;
  location: Meta["location"];
  entities: EntityStatus[];
}

export interface ActivityEntry {
  ts: string;
  kind: string;
  entity_id: string | null;
  message: string;
  [key: string]: unknown;
}

export interface LearnedEvent {
  event_type: string;
  data: Record<string, unknown>;
  time: string;
  matcher: Matcher;
}

// Minimal slice of Home Assistant's frontend `hass` object that the panel uses.
export interface HassEntity {
  entity_id: string;
  state: string;
  attributes: Record<string, unknown> & { friendly_name?: string };
  last_changed: string;
}

export interface Hass {
  states: Record<string, HassEntity>;
  services: Record<string, Record<string, unknown>>;
  user: { name: string; is_admin: boolean };
  themes: { darkMode?: boolean };
  config: { time_zone: string };
  language: string;
  callWS<T>(msg: Record<string, unknown>): Promise<T>;
  connection: {
    subscribeMessage<T>(cb: (msg: T) => void, msg: Record<string, unknown>): Promise<() => Promise<void>>;
  };
}

/** Result of shabbot/routine/check for one routine row over the next year. */
export interface RowCheck {
  index: number;
  total: number;
  next_day: number;
  invalid: number;
  always_invalid: boolean;
  error: string | null;
  first: { key: string; title: string; start: string; end: string; next_day: boolean } | null;
  next_day_example: { key: string; title: string; start: string; end: string } | null;
  invalid_example: { key: string; title: string } | null;
  before_start: number;
  after_end: number;
  before_start_example: { key: string; title: string; start: string; end: string } | null;
  after_end_example: { key: string; title: string; start: string; end: string } | null;
}

/** One side of a conflict: a row that wants the device in `state`. */
export interface ConflictSide {
  entity_id: string;
  name: string;
  routine_id: string;
  routine_name: string;
  action_id: string;
  row: number | null;
  part: Part | null;
  state: "on" | "off";
  instance_key: string;
}

/** Two rows that want opposite states for one device at the same time. */
export interface Conflict {
  /** same: one entity, rows tie; otherwise two entities for one device. */
  kind: "same" | "wrapper" | "group" | "device";
  a: ConflictSide;
  b: ConflictSide;
  start: string;
  end: string;
  count: number;
}

/** One device change in test mode, and the row time that caused it. */
export interface SimCommand {
  entity_id: string;
  state: "on" | "off";
  attrs: { brightness?: number; temperature?: number };
  routine_name: string;
  instance_key: string;
  action_id: string;
  cause: "start" | "end";
  expr: string;
}

/** All device changes scheduled for one moment. */
export interface SimStep {
  at: string;
  commands: SimCommand[];
}

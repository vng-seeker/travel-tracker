export interface Trip {
  id: number;
  name: string;
  country: string;
  description: string | null;
  start_date: string | null;
  end_date: string | null;
  travel_style: string | null;
  ai_context: string | null;
  language: string;
  center_lat: number;
  center_lng: number;
  center_zoom: number;
  cover_photo_id: number | null;
  enabled_views: string[];
  default_view: string;
  created_at: string;
  photo_count: number;
  date_range_start: string | null;
  date_range_end: string | null;
}

export interface Folder {
  id: number;
  trip_id: number;
  parent_id: number | null;
  name: string;
  description: string | null;
  position: number;
  photo_count: number;
  cover_thumbnail: string | null;
  created_at: string;
}

export interface TripAccess {
  is_owner: boolean;
  read_all: boolean;
  download_all: boolean;
  read_folders: number[];
  download_folders: number[];
}

export type DownloadFormat = "web" | "original";

export interface DownloadFormatStatus {
  status: "idle" | "building" | "ready" | "stale" | "error";
  size: number | null;
  built_at: string | null;
  photo_count: number | null;
  available: boolean;
}

export interface TripDownloads {
  web: DownloadFormatStatus;
  original: DownloadFormatStatus;
}

export interface AdminUser {
  id: number;
  username: string;
  created_at: string;
  last_login_at: string | null;
}

export interface Photo {
  id: number;
  trip_id: number | null;
  folder_id: number | null;
  filename: string;
  original_name: string;
  taken_at: string | null;
  latitude: number | null;
  longitude: number | null;
  location_name: string | null;
  category: string | null;
  ai_description: string | null;
  thumbnail_path: string | null;
  web_path: string | null;
  processing_status: string;
  created_at: string;
}

export interface DaySummary {
  id: number;
  trip_id: number | null;
  day: string;
  ai_summary: string | null;
  highlights: string | null;
  created_at: string;
}

export interface DayInfo {
  day: string;
  photo_count: number;
  has_summary: boolean;
  summary: string | null;
  summary_id: number | null;
}

export interface TripStats {
  total_photos: number;
  total_days: number;
  categories: Record<string, number>;
  date_range: {
    start: string | null;
    end: string | null;
  };
}

export interface Person {
  id: number;
  trip_id: number;
  name: string;
  role: string | null;
  description: string | null;
  face_count: number;
  photo_count: number;
  sample_crops: string[];
  created_at: string;
}

export interface Face {
  id: number;
  photo_id: number;
  person_id: number | null;
  crop_path: string | null;
  bbox_x: number;
  bbox_y: number;
  bbox_w: number;
  bbox_h: number;
  confidence: number;
  person_name: string | null;
}

export interface FaceGroup {
  representative_crop: string | null;
  face_ids: number[];
  crops: string[];
  count: number;
}

export interface Album {
  album_title: string;
  album_description: string;
  photos: Photo[];
  filter_summary?: string | null;
}

export interface SavedAlbumSummary {
  id: number;
  trip_id: number;
  title: string;
  description: string | null;
  photo_count: number;
  cover_thumbnail: string | null;
  created_at: string;
}

export interface SavedAlbumFull {
  id: number;
  title: string;
  description: string | null;
  photos: Photo[];
  created_at: string;
}

export interface AppSettings {
  ai_provider: string;
  ollama_base_url: string;
  ollama_model: string;
  llamacpp_base_url: string;
  llamacpp_model: string;
  claude_model: string;
}

export interface OllamaStatus {
  status: string;
  models: string[];
  current_model: string;
  current_model_available: boolean;
  error?: string;
}

export interface LlamacppStatus {
  status: string;
  model_path?: string;
  vision?: boolean;
  error?: string;
}

export type ViewMode = "map" | "timeline" | "upload" | "people" | "album" | "folders" | "settings";

// ── Gazette Famileo ─────────────────────────────────────────
export interface FamileoPhoto {
  id: number;
  taken_at: string | null;
  city: string | null;
  caption: string | null;
  include: boolean;
  face_count: number;
  width: number;
  height: number;
  thumb_url: string;
  web_url: string;
  famileo_post_id?: string | null;
}

export interface FamileoMoment {
  id: number;
  position: number;
  started_at: string | null;
  city: string | null;
  context: string | null;
  photos: FamileoPhoto[];
}

export interface DirectoryPerson {
  id: number;
  trip_id: number | null;
  name: string;
  role: string | null;
  description: string | null;
  face_count: number;
  photo_count: number;
  gazette_count: number;
  sample_crops: string[];
  trips: { id: number; name: string }[];
  created_at: string | null;
}

export interface GazetteFace {
  face_id: number;
  famileo_photo_id: number | null;
  crop_path: string | null;
  person_id: number | null;
  person_name: string | null;
  role: string | null;
  confirmed: boolean;
}

export interface FamileoEdition {
  closing_date: string | null;
  closing_label: string | null;
  status: string | null;
  prepared: boolean;
  prepared_at: string | null;
  period_start: string | null;
  period_end: string | null;
  photos_in_period: number;
  included_count: number;
  target_min: number;
  target_max: number;
  moments: FamileoMoment[];
}

export interface GazetteEditionSummary {
  closing_date: string;
  closing_label: string;
  status: string | null;
  prepared_at: string | null;
  included_count: number;
  photo_count: number;
  cover_photo_id: number | null;
}

export interface SessionInfo {
  authenticated: boolean;
  role: "admin" | "share" | null;
  username?: string | null;
}

export interface Share {
  id: number;
  trip_id: number;
  token: string;
  label: string | null;
  has_password: boolean;
  expires_at: string | null;
  revoked: boolean;
  can_download: boolean;
  scope_all: boolean;
  folder_ids: number[];
  folder_names: string[];
  created_at: string;
  last_accessed_at: string | null;
}

export interface ShareInfo {
  trip_name: string;
  requires_password: boolean;
  valid: boolean;
}

CREATE TABLE IF NOT EXISTS generation_job_live (
  job_id     BIGINT UNSIGNED NOT NULL,
  event_key  VARCHAR(120) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  kind       ENUM('message','reasoning') NOT NULL,
  body       TEXT NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (job_id, event_key),
  CONSTRAINT fk_job_live_job FOREIGN KEY (job_id)
    REFERENCES generation_jobs (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

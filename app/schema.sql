-- Atoms workbench schema (MySQL 5.7+ / 8.x, utf8mb4)
-- 数据库 atoms 已由用户创建并授权给 atmos_user，这里只建表。
-- Run once:  mysql -u atmos_user -p atmos < app/schema.sql

USE atmos;

CREATE TABLE IF NOT EXISTS projects (
  id                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  public_id          CHAR(26)        NOT NULL,
  owner_token        CHAR(64)        NOT NULL,
  title              VARCHAR(200)    NOT NULL,
  session_id         VARCHAR(64)     NULL,
  current_version_id BIGINT UNSIGNED NULL,
  invite_code_id     BIGINT UNSIGNED NULL,
  created_at         DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at         DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP
                                     ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_projects_public_id (public_id),
  KEY idx_projects_owner (owner_token, updated_at),
  KEY idx_projects_current (current_version_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS generation_jobs (
  id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  public_id        CHAR(26)        NOT NULL,
  project_id       BIGINT UNSIGNED NOT NULL,
  kind             ENUM('generate','modify') NOT NULL,
  prompt           MEDIUMTEXT      NOT NULL,
  base_version_id  BIGINT UNSIGNED NULL,
  expected_current_version_id BIGINT UNSIGNED NULL,
  status           ENUM('queued','running','succeeded','failed','cancelled') NOT NULL DEFAULT 'queued',
  stop_requested_at DATETIME       NULL,
  replacement_prompt MEDIUMTEXT    NULL,
  replacement_base_version_id BIGINT UNSIGNED NULL,
  error            TEXT            NULL,
  note             VARCHAR(255)    NULL,
  session_id_used  VARCHAR(64)     NULL,
  round_started_at DATETIME(3)     NULL,
  result_version_id BIGINT UNSIGNED NULL,
  worker_token     CHAR(32)        NULL,
  invite_code_id   BIGINT UNSIGNED NULL,
  client_ip        VARCHAR(45)     NULL,
  created_at       DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  started_at       DATETIME        NULL,
  finished_at      DATETIME        NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_jobs_public_id (public_id),
  KEY idx_jobs_queue (status, id),
  KEY idx_jobs_project (project_id, id),
  KEY idx_jobs_invite (invite_code_id, created_at),
  KEY idx_jobs_ip (client_ip, created_at),
  KEY idx_jobs_created (created_at),
  CONSTRAINT fk_jobs_project FOREIGN KEY (project_id)
    REFERENCES projects (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS project_versions (
  id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  project_id       BIGINT UNSIGNED NOT NULL,
  version_no       INT             NOT NULL,
  html             MEDIUMTEXT      NOT NULL,
  size_bytes       INT UNSIGNED    NOT NULL,
  summary          VARCHAR(1000)   NULL,
  user_note        VARCHAR(1000)   NULL,
  is_favorite      TINYINT(1)      NOT NULL DEFAULT 0,
  source_project_title VARCHAR(200) NULL,
  source_version_no INT            NULL,
  job_id           BIGINT UNSIGNED NULL,
  artifact_file_id VARCHAR(64)     NULL,
  created_at       DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_versions_project_no (project_id, version_no),
  UNIQUE KEY uk_versions_job (job_id),
  CONSTRAINT fk_versions_project FOREIGN KEY (project_id)
    REFERENCES projects (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS invite_codes (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  code_hash    CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  label        VARCHAR(100) NOT NULL,
  daily_limit  INT NOT NULL DEFAULT 0,
  note         VARCHAR(255) NULL,
  revoked_at   DATETIME NULL,
  last_used_at DATETIME NULL,
  created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_invite_hash (code_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

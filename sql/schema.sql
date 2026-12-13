-- FixMind AI database schema (MySQL 8 / MariaDB 10.5+)
CREATE DATABASE IF NOT EXISTS fixmind_ai CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE fixmind_ai;

CREATE TABLE IF NOT EXISTS machines (
  id           VARCHAR(10)  NOT NULL PRIMARY KEY,           -- MCH-001 .. MCH-005
  name         VARCHAR(60)  NOT NULL UNIQUE,
  product_type CHAR(1)      NOT NULL,                       -- AI4I quality variant L / M / H used as model input
  description  VARCHAR(255) NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS sensor_readings (
  id            BIGINT AUTO_INCREMENT PRIMARY KEY,
  machine_id    VARCHAR(10) NOT NULL,
  air_temp_k    DOUBLE NOT NULL,
  process_temp_k DOUBLE NOT NULL,
  rpm           DOUBLE NOT NULL,
  torque_nm     DOUBLE NOT NULL,
  tool_wear_min DOUBLE NOT NULL,
  source        ENUM('simulation','csv_upload','manual_whatif') NOT NULL DEFAULT 'simulation',
  run_id        VARCHAR(40) NULL,
  recorded_at   DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  INDEX idx_read_machine_time (machine_id, recorded_at),
  CONSTRAINT fk_read_machine FOREIGN KEY (machine_id) REFERENCES machines(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS predictions (
  id               BIGINT AUTO_INCREMENT PRIMARY KEY,
  reading_id       BIGINT NOT NULL,
  machine_id       VARCHAR(10) NOT NULL,
  model_name       VARCHAR(40) NOT NULL,
  failure_predicted TINYINT(1) NOT NULL,
  failure_prob     DOUBLE NOT NULL,
  confidence       DOUBLE NOT NULL,
  twf_prob DOUBLE NOT NULL, hdf_prob DOUBLE NOT NULL, pwf_prob DOUBLE NOT NULL,
  osf_prob DOUBLE NOT NULL, rnf_prob DOUBLE NOT NULL,
  predicted_modes  VARCHAR(40) NOT NULL DEFAULT '',
  risk_level       ENUM('normal','warning','high','critical') NOT NULL DEFAULT 'normal',
  created_at       DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  INDEX idx_pred_machine_time (machine_id, created_at),
  INDEX idx_pred_risk (risk_level),
  CONSTRAINT fk_pred_reading FOREIGN KEY (reading_id) REFERENCES sensor_readings(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS alerts (
  id               BIGINT AUTO_INCREMENT PRIMARY KEY,
  machine_id       VARCHAR(10) NOT NULL,
  machine_name     VARCHAR(60) NOT NULL,
  fault_code       VARCHAR(10) NOT NULL,                    -- TWF/HDF/PWF/OSF/RNF/SENSOR
  fault_type       VARCHAR(80) NOT NULL,
  severity         ENUM('warning','high','critical') NOT NULL,
  status           ENUM('active','acknowledged','resolved','superseded') NOT NULL DEFAULT 'active',
  failure_prob     DOUBLE NOT NULL,
  readings_json    TEXT NOT NULL,                           -- sensor snapshot when alert opened
  last_readings_json TEXT NULL,                             -- latest snapshot while still ongoing
  recommended_action TEXT NOT NULL,
  voice_message    TEXT NULL,                               -- text spoken by SpeechSynthesis
  message_source   ENUM('pending','gemini','template') NOT NULL DEFAULT 'pending',
  occurrences      INT NOT NULL DEFAULT 1,
  reading_id       BIGINT NULL,
  prediction_id    BIGINT NULL,
  run_id           VARCHAR(40) NULL,
  first_seen       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_seen        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  acknowledged_at  DATETIME NULL,
  resolved_at      DATETIME NULL,
  resolved_by      VARCHAR(30) NULL,                        -- user / system / reset / superseded
  INDEX idx_alert_status (status), INDEX idx_alert_machine (machine_id, status),
  INDEX idx_alert_time (first_seen),
  CONSTRAINT fk_alert_machine FOREIGN KEY (machine_id) REFERENCES machines(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS manuals (
  id            INT AUTO_INCREMENT PRIMARY KEY,
  filename      VARCHAR(255) NOT NULL,
  original_name VARCHAR(255) NOT NULL,
  pages         INT NOT NULL DEFAULT 0,
  chunk_count   INT NOT NULL DEFAULT 0,
  uploaded_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS manual_chunks (
  id          BIGINT AUTO_INCREMENT PRIMARY KEY,
  manual_id   INT NOT NULL,
  page_no     INT NOT NULL,
  chunk_index INT NOT NULL,
  content     TEXT NOT NULL,
  CONSTRAINT fk_chunk_manual FOREIGN KEY (manual_id) REFERENCES manuals(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS chat_history (
  id          BIGINT AUTO_INCREMENT PRIMARY KEY,
  machine_id  VARCHAR(10) NULL,
  alert_id    BIGINT NULL,
  question    TEXT NOT NULL,
  answer      MEDIUMTEXT NOT NULL,
  sources_json TEXT NULL,
  answered_by ENUM('gemini','evidence_only') NOT NULL,
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS reports (
  id          INT AUTO_INCREMENT PRIMARY KEY,
  title       VARCHAR(150) NOT NULL,
  report_type ENUM('pdf','csv') NOT NULL,
  scope       VARCHAR(40) NOT NULL,
  file_name   VARCHAR(255) NOT NULL,
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS model_metrics (
  id          INT AUTO_INCREMENT PRIMARY KEY,
  model_name  VARCHAR(40) NOT NULL,
  target      VARCHAR(20) NOT NULL,
  accuracy DOUBLE, prec DOUBLE, recall DOUBLE, f1 DOUBLE, roc_auc DOUBLE,
  train_rows INT, test_rows INT,
  trained_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_mm (model_name, target)
) ENGINE=InnoDB;

-- ---------------- Phase 2 / Milestone 2: Auth, Troubleshooting & Escalation ----------------
CREATE TABLE IF NOT EXISTS users (
  id                     INT AUTO_INCREMENT PRIMARY KEY,
  username               VARCHAR(60)  NOT NULL UNIQUE,
  full_name              VARCHAR(100) NOT NULL,
  email                  VARCHAR(150) NULL,
  role                   ENUM('admin','operator','technician') NOT NULL DEFAULT 'operator',
  password_hash          VARCHAR(255) NOT NULL,
  is_active              TINYINT(1)   NOT NULL DEFAULT 1,
  assigned_machines_json TEXT NULL,
  created_at             DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_user_role (role, is_active)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS troubleshooting_cases (
  id                 BIGINT AUTO_INCREMENT PRIMARY KEY,
  case_code          VARCHAR(24)  NOT NULL UNIQUE,
  machine_id         VARCHAR(10)  NOT NULL,
  machine_type       CHAR(1)      NOT NULL,
  reported_by        INT          NULL,
  alert_id           BIGINT       NULL,
  prediction_id      BIGINT       NULL,
  error_code         VARCHAR(40)  NOT NULL,
  symptoms           TEXT         NOT NULL,
  observed_behaviour TEXT         NOT NULL,
  operator_notes     TEXT         NULL,
  status             ENUM('open','in_progress','solved','not_solved','escalated','closed') NOT NULL DEFAULT 'open',
  current_attempt_no INT          NOT NULL DEFAULT 1,
  most_likely_fault  VARCHAR(120) NULL,
  confidence_label   ENUM('low','medium','high') NOT NULL DEFAULT 'medium',
  final_resolution   TEXT         NULL,
  resolved_by        INT          NULL,
  created_at         DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at         DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  resolved_at        DATETIME     NULL,
  INDEX idx_case_machine_status (machine_id, status),
  INDEX idx_case_error_code (error_code),
  INDEX idx_case_status_time (status, created_at),
  INDEX idx_case_reporter (reported_by),
  CONSTRAINT fk_case_machine    FOREIGN KEY (machine_id)    REFERENCES machines(id),
  CONSTRAINT fk_case_reporter   FOREIGN KEY (reported_by)   REFERENCES users(id) ON DELETE SET NULL,
  CONSTRAINT fk_case_resolver   FOREIGN KEY (resolved_by)   REFERENCES users(id) ON DELETE SET NULL,
  CONSTRAINT fk_case_alert      FOREIGN KEY (alert_id)      REFERENCES alerts(id) ON DELETE SET NULL,
  CONSTRAINT fk_case_prediction FOREIGN KEY (prediction_id) REFERENCES predictions(id) ON DELETE SET NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS troubleshooting_attempts (
  id                BIGINT AUTO_INCREMENT PRIMARY KEY,
  case_id           BIGINT NOT NULL,
  attempt_no        INT NOT NULL,
  diagnosis_type    ENUM('initial','alternative') NOT NULL DEFAULT 'initial',
  most_likely_fault VARCHAR(120) NOT NULL,
  confidence_note   VARCHAR(255) NOT NULL,
  root_causes_json  MEDIUMTEXT NOT NULL,
  steps_json        MEDIUMTEXT NOT NULL,
  evidence_json     MEDIUMTEXT NULL,
  ml_snapshot_json  TEXT NULL,
  answered_by       ENUM('gemini','rule_engine') NOT NULL DEFAULT 'rule_engine',
  steps_tried_json  TEXT NULL,
  outcome           ENUM('pending','solved','not_solved') NOT NULL DEFAULT 'pending',
  operator_feedback TEXT NULL,
  created_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  feedback_at       DATETIME NULL,
  UNIQUE KEY uq_case_attempt (case_id, attempt_no),
  INDEX idx_attempt_outcome (outcome),
  CONSTRAINT fk_attempt_case FOREIGN KEY (case_id) REFERENCES troubleshooting_cases(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS escalations (
  id                   BIGINT AUTO_INCREMENT PRIMARY KEY,
  ticket_code          VARCHAR(24) NOT NULL UNIQUE,
  case_id              BIGINT NOT NULL,
  machine_id           VARCHAR(10) NOT NULL,
  requested_by         INT NULL,
  assigned_to          INT NULL,
  priority             ENUM('low','medium','high','critical') NOT NULL DEFAULT 'high',
  status               ENUM('open','in_progress','resolved') NOT NULL DEFAULT 'open',
  reason               TEXT NOT NULL,
  handoff_summary_json MEDIUMTEXT NOT NULL,
  technician_notes     TEXT NULL,
  resolution_outcome   TEXT NULL,
  created_at           DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at           DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  resolved_at          DATETIME NULL,
  INDEX idx_esc_status_prio (status, priority),
  INDEX idx_esc_assigned (assigned_to, status),
  INDEX idx_esc_machine (machine_id, status),
  CONSTRAINT fk_esc_case      FOREIGN KEY (case_id)      REFERENCES troubleshooting_cases(id) ON DELETE CASCADE,
  CONSTRAINT fk_esc_machine   FOREIGN KEY (machine_id)   REFERENCES machines(id),
  CONSTRAINT fk_esc_requester FOREIGN KEY (requested_by) REFERENCES users(id) ON DELETE SET NULL,
  CONSTRAINT fk_esc_assignee  FOREIGN KEY (assigned_to)  REFERENCES users(id) ON DELETE SET NULL
) ENGINE=InnoDB;

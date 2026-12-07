-- ============================================================
-- 聊天室 MySQL 8.0 建库建表脚本（以 root 执行）
-- 用法：mysql -u root -p < sql/01_schema.sql
-- ============================================================
CREATE DATABASE IF NOT EXISTS chatroom
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_0900_ai_ci;

USE chatroom;

-- ------------------------------------------------------------
-- 账号表：昵称唯一性的最终裁决
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS accounts (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  nickname      VARCHAR(32)     NOT NULL COMMENT '昵称，1-32 字符',
  created_at    DATETIME(3)     NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  last_login_at DATETIME(3)     NULL,
  status        TINYINT         NOT NULL DEFAULT 1 COMMENT '1=正常, 0=禁用',
  PRIMARY KEY (id),
  UNIQUE KEY uk_nickname (nickname)
) ENGINE = InnoDB
  DEFAULT CHARSET = utf8mb4
  COMMENT = '账号表';

-- ------------------------------------------------------------
-- 消息表：归档后的持久事实
-- idem_key 与 Redis 消息体中的幂等键同值，唯一索引负责重复归档去重
-- user_seq 为同一昵称内的消息序号，与昵称组成复合唯一索引
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS messages (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  idem_key    CHAR(32)        NOT NULL COMMENT '幂等键（32 位十六进制）',
  nickname    VARCHAR(32)     NOT NULL COMMENT '昵称（冗余存储，避免关联账号表）',
  user_seq    INT UNSIGNED    NOT NULL COMMENT '同昵称内消息序号，从 1 递增',
  content     VARCHAR(500)    NOT NULL,
  sent_at     DATETIME(3)     NOT NULL COMMENT '发送时间（毫秒精度）',
  archived_at DATETIME(3)     NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '归档时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_idem (idem_key),
  UNIQUE KEY uk_nick_seq (nickname, user_seq),
  KEY idx_sent_at (sent_at),
  KEY idx_nick_sent (nickname, sent_at)
) ENGINE = InnoDB
  DEFAULT CHARSET = utf8mb4
  COMMENT = '消息表（冷区）';

-- ------------------------------------------------------------
-- 审计表：登录 / 登出
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_logs (
  id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  nickname   VARCHAR(32)     NOT NULL,
  action     ENUM('login', 'logout') NOT NULL,
  ip         VARCHAR(45)     NOT NULL COMMENT '来源 IP，兼容 IPv6',
  created_at DATETIME(3)     NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  KEY idx_nick_time (nickname, created_at)
) ENGINE = InnoDB
  DEFAULT CHARSET = utf8mb4
  COMMENT = '审计日志表';

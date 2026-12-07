-- ============================================================
-- 创建应用专用账号（以 root 执行）
-- 用法：mysql -u root -p < sql/02_user.sql
-- 应用只拥有 chatroom 库的增删改查权限，不直接使用 root
-- ============================================================
CREATE USER IF NOT EXISTS 'chat_app'@'localhost'
  IDENTIFIED WITH mysql_native_password BY 'ChatApp@123';
CREATE USER IF NOT EXISTS 'chat_app'@'127.0.0.1'
  IDENTIFIED WITH mysql_native_password BY 'ChatApp@123';

GRANT SELECT, INSERT, UPDATE, DELETE ON chatroom.* TO 'chat_app'@'localhost';
GRANT SELECT, INSERT, UPDATE, DELETE ON chatroom.* TO 'chat_app'@'127.0.0.1';
FLUSH PRIVILEGES;

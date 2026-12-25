bugfix: 修复 `IdempotencyStore.normalize_key`（strip 去首尾空白、拒绝纯空白、ASCII 小写归一化），并确保 `now >= expires_at` 时允许用新 payload 重新预留不报冲突；同步更新单测。

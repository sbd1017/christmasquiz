-- Part of what each team's join link is made from (quiz.security.join_token). Changing it ends the old link.
ALTER TABLE teams ADD COLUMN join_nonce TEXT NOT NULL DEFAULT '';

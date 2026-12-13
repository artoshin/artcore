#!/usr/bin/env bash
# Superseded: the chain is stored in SQLite (chain.db), not chain.json any more.
# This wrapper keeps the old name working -- set ARTCOIN_BACKUP_REMOTE to upload.
exec "$(dirname "$0")/backup_chain_db.sh" "$@"

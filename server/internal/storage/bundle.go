package storage

import (
	"database/sql"
	"encoding/json"
	"os"
)

// initBundle binds the bundled services only in the transaction creating the first admin.
func (s *Store) initBundle(tx *sql.Tx, path string) error {
	token := Token(32)
	sealed, err := s.Seal("v1:", token)
	if err != nil {
		return err
	}
	if _, err = tx.Exec(`INSERT INTO devices(id,name,address,created_at) VALUES('redroid','ReDroid','redroid:5555',datetime('now'));
		INSERT INTO user_devices(username,device_id) VALUES('admin','redroid');
		INSERT INTO user_alas_configs(username,config_name,config_key,device_id,can_edit,is_default,updated_at)
			VALUES('admin','alas','alas','redroid',1,1,unixepoch());
		INSERT OR REPLACE INTO settings(key,value) VALUES
			('alas_base_url','http://alas:22267'),('alas_current_config','alas'),('alas_enabled','true'),
			('alas_setup_skipped','true'),('alas_token',?)`, sealed); err != nil {
		return err
	}
	// ALAS mounts only this volume read-only, never the gateway database or encryption key.
	data, err := json.Marshal(map[string]string{"api_token": token})
	if err != nil {
		return err
	}
	return os.WriteFile(path, data, 0600)
}

package storage

import "database/sql"

// initBundle keeps the display name distinct from the internal ID that public views redact.
func initBundle(tx *sql.Tx) error {
	_, err := tx.Exec(`INSERT INTO devices(id,name,address,created_at) VALUES('redroid','ReDroid 01','redroid:5555',datetime('now'));
		INSERT INTO user_devices(username,device_id) VALUES('admin','redroid');
		INSERT INTO user_alas_configs(username,config_name,config_key,device_id,can_edit,is_default,updated_at)
			VALUES('admin','alas','alas','redroid',1,1,unixepoch());
		INSERT OR REPLACE INTO settings(key,value) VALUES
			('alas_base_url','http://alas:22267'),('alas_current_config','alas'),('alas_enabled','true')`)
	return err
}

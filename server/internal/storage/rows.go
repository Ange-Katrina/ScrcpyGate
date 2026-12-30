package storage

import "database/sql"

// Rows returns explicitly selected columns with their SQL aliases for API projections.
func Rows(db interface {
	Query(string, ...any) (*sql.Rows, error)
}, query string, args ...any) ([]map[string]any, error) {
	rows, e := db.Query(query, args...)
	if e != nil {
		return nil, e
	}
	defer rows.Close()
	cols, e := rows.Columns()
	if e != nil {
		return nil, e
	}
	values := make([]any, len(cols))
	ptrs := make([]any, len(cols))
	for i := range cols {
		ptrs[i] = &values[i]
	}
	out := []map[string]any{}
	for rows.Next() {
		if e := rows.Scan(ptrs...); e != nil {
			return nil, e
		}
		row := make(map[string]any, len(cols))
		for i, key := range cols {
			row[key] = values[i]
		}
		out = append(out, row)
	}
	return out, rows.Err()
}

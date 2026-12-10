ALTER TABLE deployment ADD COLUMN release_label text CHECK (release_label <> '');

GRANT INSERT (release_label) ON deployment TO dogstack_ci;

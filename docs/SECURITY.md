# Security and data safety

- Transport is Windows WPD/MTP over the connected USB device. There is no ADB, network socket, server, or cloud upload.
- Local names and metadata stay on the PC. Logs are local JSON Lines.
- No operation recursively clears a destination folder.
- Remote overwrite stages a unique file and verifies its size before attempting rename/replace. Device rename behavior is provider-specific; rollback failures are surfaced with the backup name.
- Rename fallback writes a local recovery journal before removing the old remote object. The journal and any recovery copy stay under `%LOCALAPPDATA%\USB-Turbo-Transfer\recovery`; they are removed after a verified replacement or restoration and retained for manual recovery if those steps fail or the helper is forcibly stopped.
- Local downloads stage in the destination directory and replace the final file only after size verification.
- Test and benchmark data are created only when the user runs those actions.
- No drivers, kernel components, services, or USB filters are installed by the project.

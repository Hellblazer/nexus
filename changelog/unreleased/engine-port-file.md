### Added

- **`NX_SERVICE_PORT_FILE`: the engine writes the port it bound to a file.** With `NX_SERVICE_PORT=0` the OS picks the port, and the caller that started the engine reads the number from the file the engine writes once it is listening (decimal and a newline, owner-only, by temp file and atomic rename). Unset, nothing is written. A write that fails stops the boot with `event=port_file_write_failed`.

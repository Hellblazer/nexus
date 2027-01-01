### Added

- **`engine_qualification.py evidence` reads the mac-arm64 and windows-x64 harness layouts.** It reads the 1.0.5 layouts of both as well as the linux one, keeps each platform's matrix cells apart in a record of several platforms, and checks a held tag's release run (nexus-qouqu.1.21, nexus-qouqu.1.24, RDR-272). Each claim has one pass condition for all three layouts, and `docs/engine-qualifications/README.md` states the files a native harness writes. A record from 1.0.5 on, and every native platform, carries the three extra matrix cells and linux's scope set.

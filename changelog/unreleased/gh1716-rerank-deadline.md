### Fixed

- **Closing a rerank's ONNX admission permit twice no longer raises the engine's concurrency cap** (GH #1716). The hold the admission wrapper hands the cross-encoder released a permit on every close, so a second close added a permit to the semaphore for good. The release now happens once per hold.

### Fixed

- A registration or import of a label that only a retired collection holds takes its tuple advisory lock before the label-reuse check locks that retired row. Before, on an install whose live-tuple index is not built yet, the check's row lock came first and the tuple lock after it, against the order every other writer keeps (advisory locks, then registry rows), so a verb holding the tuple lock could deadlock with it. A label held by a retired collection with content is still refused by name before the tuple or the model is judged.

class RecoveryCheckpointBlocked(RuntimeError):
    def __init__(self, code: str = "recovery_checkpoint_unavailable") -> None:
        self.code = code
        super().__init__(code)

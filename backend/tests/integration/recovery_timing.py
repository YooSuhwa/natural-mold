from collections.abc import Awaitable, Callable
from time import monotonic
from types import TracebackType


class RecoveryTiming:
    def __init__(self) -> None:
        self.start = monotonic()
        self.points: dict[str, int] = {}

    def mark(self, stage: str) -> None:
        self.points.setdefault(stage, round((monotonic() - self.start) * 1000))

    def observe[**P, T](
        self, stage: str, fn: Callable[P, Awaitable[T]]
    ) -> Callable[P, Awaitable[T]]:
        async def measured(*args: P.args, **kwargs: P.kwargs) -> T:
            self.mark(stage)
            return await fn(*args, **kwargs)

        return measured

    def __enter__(self) -> "RecoveryTiming":
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if error is None:
            return
        self.mark("failure")
        for key, ms in self.points.items():
            error.add_note(f"recovery timing: {key} {ms}ms")

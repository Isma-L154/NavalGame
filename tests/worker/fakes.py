class FakeStorage:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.cleared = False
        self.reads = 0
        self.failing = False

    async def get(self, key: str) -> str | None:
        self.reads += 1
        return self.values.get(key)

    async def put(self, key: str, value: str) -> None:
        if self.failing:
            raise RuntimeError("storage unavailable")
        self.values[key] = value

    async def deleteAll(self) -> None:  # noqa: N802 - Durable Object storage API name
        self.values.clear()
        self.cleared = True

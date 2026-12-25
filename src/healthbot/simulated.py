from healthbot.contracts import Send


class SimulatedDialogue:
    """Placeholder without a model, key or cost, until orchestration is connected."""

    async def turn(self, call_ref: str, text: str, send: Send) -> None:
        await send("[Simulado] El diálogo todavía no está conectado.")

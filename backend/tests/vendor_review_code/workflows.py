from druks.workflows import Workflow


class Compare(Workflow):
    async def run(self) -> None:
        """Compares the plans of two vendors."""

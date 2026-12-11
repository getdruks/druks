from druks import ui

from vendor_review_code.manifest import Plan


@ui.page("/")
async def plans():
    return ui.Page("Plans", description=f"Each row of {Plan.__table__.name}.")

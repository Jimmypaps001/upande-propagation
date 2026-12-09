"""The Propagation desktop tile (Frappe doesn't create one when the app is installed after the site)."""


def ensure():
	from upande_production.patches.ensure_production_desktop_icon import ensure_tiles
	ensure_tiles("upande_propagation", (("Propagation", "App"),))

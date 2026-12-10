# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""Before the model sync: the Summer Flower propagation / motherstock DocTypes still in module "Summer Flowers" on
a site where upande_summer_flowers is no longer installed move into "Upande Propagation", so the sync adopts their
tables instead of remove_orphan_doctypes deleting them. While that app is installed this does nothing: the move
happens in before_app_uninstall (summer_flowers_adoption.py says why). Idempotent."""

from upande_propagation import summer_flowers_adoption


def execute():
	if summer_flowers_adoption.old_app_installed():
		return
	summer_flowers_adoption.adopt()

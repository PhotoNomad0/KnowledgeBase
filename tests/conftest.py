import os

# Keep tests independent of the developer's saved settings (kb config / chat choices)
os.environ["KB_CONFIG"] = os.path.join(os.path.dirname(__file__), "_no_such_dir", "config.json")

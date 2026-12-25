import os
import sys

# Change to the root directory
script_dir = os.path.dirname(os.path.abspath(__file__))
root_dir = os.path.dirname(script_dir)
os.chdir(root_dir)
sys.path[:0] = [os.path.join(root_dir, "src"), root_dir]

from muse.core.muse_spot_profile import MuseSpotProfile
from muse.core.run import Run
from muse.core.run_config import RunConfig
from muse.utils.config import config

if __name__ == "__main__":
    config.directories = ["C:\\Users\\tehal\\audio\\Classical"]
    MuseSpotProfile.topic_discussion_chance_factor = 1
    MuseSpotProfile.chance_speak_before_track = 0
    run_config = RunConfig()
    run_config.directories = list(config.get_subdirectories().keys())
    run_config.extend = False
    run = Run(run_config)
    run.execute()

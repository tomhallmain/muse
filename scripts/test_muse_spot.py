import os
import sys

# Change to the root directory
script_dir = os.path.dirname(os.path.abspath(__file__))
root_dir = os.path.dirname(script_dir)
os.chdir(root_dir)
sys.path[:0] = [os.path.join(root_dir, "src"), root_dir]

# from time import sleep

from muse.library_data.media_track import MediaTrack
from muse.core.run import Run
from muse.core.run_config import RunConfig
from muse.utils.globals import TrackResult


MULTI_MODEL = ("tts_models/multilingual/multi-dataset/xtts_v2", "Royston Min", "en")

if __name__ == '__main__':
    track = MediaTrack(r"F:\iTunes Music\conductor Evgeny Svetlanov\Symphony No. 3\03 5th Movement_ Lustig En Tempo Und.m4a")
    muse = Run(RunConfig()).muse
    spot_profile = muse.get_spot_profile(track_result=TrackResult(track=track), skip_track=True)
    muse.teach_language(spot_profile)
    # teach_language only queues the speech.
    muse.voice.finish_speaking()



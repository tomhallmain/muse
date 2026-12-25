from copy import deepcopy
import json

from muse.utils.globals import Globals, PlaylistSortType, PlaybackMasterStrategy

class RunnerAppConfig:
    # Saved keys that load into an attribute of a different name: {saved key: attribute}.
    RENAMED_KEYS = {"overwrite": "rescan"}

    def __init__(self):
        self.workflow_type = PlaylistSortType.RANDOM.name
        self.playback_master_strategy = PlaybackMasterStrategy.ALL_MUSIC.get_translation()
        self.total = "-1"
        self.delay_time_seconds = "5"
        self.volume = 60.0
        self.directory = "ALL_MUSIC"
        self.rescan = True
        self.muse = True
        self.extend = True
        self.enable_dynamic_volume = True
        self.enable_long_track_splitting = False
        self.long_track_splitting_time_cutoff_minutes  = 20
        self.use_system_lang_for_all_topics = True
        self.check_entire_playlist = False

    def set_from_run_config(self, args):
        pass

    @staticmethod
    def from_dict(_dict):
        app_config = RunnerAppConfig()
        for key in _dict:
            attr = RunnerAppConfig.RENAMED_KEYS.get(key, key)
            if hasattr(app_config, attr):
                setattr(app_config, attr, _dict[key])
            else:
                raise Exception("Invalid property: " + str(key))
        return app_config

    def to_dict(self):
        _dict = deepcopy(self.__dict__)
        return _dict

    def __eq__(self, other):
        return self.__dict__ == other.__dict__

    def __hash__(self):
        class EnumsEncoder(json.JSONEncoder):
            def default(self, z):
                # if isinstance(z, ):
                #     return (str(z.name))
                # else:
                return super().default(z)
        return hash(json.dumps(self, cls=EnumsEncoder, sort_keys=True))

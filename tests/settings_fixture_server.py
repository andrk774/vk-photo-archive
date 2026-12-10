"""Browser QA server: temporary settings file, synthetic VK replies, no VK traffic."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from geo_web import make_server
from vk_core import VkApiError


class FixtureClient:
    def __init__(self,token,version):self.token=token
    def call(self,*args,**kwargs):
        if self.token.startswith('invalid_'):
            raise VkApiError('photos.search',5,'synthetic private error '+self.token)
        return {'items':[],'count':0}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--env',required=True);args=parser.parse_args()
    server=make_server(0,settings_path=args.env,client_factory=FixtureClient)
    print('http://127.0.0.1:'+str(server.server_port),flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()

"""Local browser fixtures. Never constructs VKClient or calls external services."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from geo_web import make_server
from geo_search import dates
from vk_core import VkApiError

STAMP=dates('2026-12-01','2026-12-07')[0]

class FixtureClient:
    def call(self,method,**params):
        if method=='photos.search':
            if params.get('q') in ('denied','VK Photo Geo'):
                raise VkApiError(method,1051,'private test value must not be displayed')
            offset=params.get('offset',0)
            return {'count':2,'items':[{'owner_id':-12,'id':offset+1,'date':STAMP,'text':'Demo photo <script>window.BAD=true</script>','lat':55,'long':60}]}
        if method=='newsfeed.search':
            assert 'offset' not in params and 'radius' not in params
            if params.get('q')=='VK Photo Geo':return {'items':[]}
            ident=2 if params.get('start_from') else 1
            return {'total_count':2,'items':[{'source_id':-12,'post_id':ident,'date':STAMP,'text':'Demo post','geo':{'coordinates':'55 60'}}], 'next_from':'page-two' if ident==1 else None}
        if method=='wall.get':
            if params['owner_id']==-13:raise VkApiError(method,15,'private test failure')
            if params.get('count')==1:return {'count':101,'items':[]}
            offset=params.get('offset',0)
            return {'count':101,'items':([{'owner_id':-12,'id':i+1,'date':STAMP-86400,'text':'old'} for i in range(100)] if offset==0 else [{'owner_id':-12,'id':101,'date':STAMP,'text':'Demo community post'}])}
        raise AssertionError('Unexpected fixture method '+method)

class FixtureCities:
    def search(self,name):return [dict(id='fixture',name='Demo city',label='Demo city',lat=55,long=60)]
    def get(self,ident):return self.search('')[0]

if __name__=='__main__':
    server=make_server(0,cities=FixtureCities(),client=FixtureClient(),settings_path=sys.argv[1])
    print('http://127.0.0.1:'+str(server.server_port),flush=True)
    try:server.serve_forever()
    finally:server.server_close()

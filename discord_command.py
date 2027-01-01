import asyncio,time,os,datetime as d
from fr24 import FR24, BoundingBox
from fr24.json import FlightListParams, flight_list
from fr24.grpc import LiveFeedPlaybackParams, live_feed_playback
from fr24.proto import parse_data
from fr24.proto.v1_pb2 import PlaybackResponse
W=BoundingBox(south=-90,north=90,west=-180,east=180)
async def main():
    async with FR24() as f:
        if os.environ.get("FR24_USERNAME"):
            for w in (0,15,40):
                await asyncio.sleep(w)
                try: await f.login({"username":os.environ["FR24_USERNAME"],"password":os.environ["FR24_PASSWORD"]}); print("login ok"); break
                except Exception as e: print("login failed",type(e).__name__)
        h=f.http
        for label,k in [("now",{}),("100d",dict(timestamp=int(time.time())-100*86400)),("360d",dict(timestamp=int(time.time())-360*86400))]:
            try:
                r=await flight_list(h.client,FlightListParams(flight="AA100",limit=100,**k),h.json_headers,h.auth); x=(r.json().get("result")or{}).get("response",{}); rows=x.get("data")or[]
                t=[(z["identification"].get("id"),str(d.datetime.fromtimestamp(z["time"]["scheduled"]["departure"],d.timezone.utc))) for z in rows]
                print("list",label,r.status_code,len(rows),x.get("page"),t[:1],t[-1:])
            except Exception as e: print("list",label,type(e).__name__)
            await asyncio.sleep(1.5)
        for label,days in [("1d",1),("100d",100),("360d",360)]:
            t=int(time.time())//86400*86400-days*86400+2*3600
            for field,val in [("flights_list","AA100"),("callsigns_list","AAL100")]:
                try:
                    q=LiveFeedPlaybackParams(bounding_box=W,timestamp=t,hfreq=0,fields={"flight","reg","route","type"}).to_proto()
                    getattr(q.live_feed_request.filters_list,field).append(val)
                    r=await live_feed_playback(h.client,q,h.grpc_headers)
                    l=parse_data(r.content,PlaybackResponse).unwrap().live_feed_response.flights_list; print("feed",label,field,len(l),[(f"{p.flightid:x}",p.callsign,p.extra_info.flight,p.extra_info.reg) for p in l[:3]])
                except Exception as e: print("feed",label,field,type(e).__name__,str(e)[:160])
                await asyncio.sleep(1.5)
asyncio.run(main())

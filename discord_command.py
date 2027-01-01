import asyncio,time,os,datetime as d
from fr24 import FR24, BoundingBox
from fr24.json import FlightListParams, flight_list
from fr24.grpc import LiveFeedPlaybackParams, live_feed_playback
from fr24.proto import parse_data
from fr24.proto.v1_pb2 import PlaybackResponse
async def main():
    async with FR24() as f:
        for w in (0,15,40):
            await asyncio.sleep(w)
            try: await f.login({"username":os.environ["FR24_USERNAME"],"password":os.environ["FR24_PASSWORD"]}); print("login ok"); break
            except Exception as e: print("login failed",type(e).__name__)
        h=f.http
        for label,k in [("now",dict(limit=100)),("now p2",dict(limit=100,page=2)),("200d",dict(limit=100,timestamp=int(time.time())-200*86400)),("360d",dict(limit=100,timestamp=int(time.time())-360*86400)),("495d",dict(limit=100,timestamp=1756166400))]:
            try:
                r=await flight_list(h.client,FlightListParams(flight="WN842",**k),h.json_headers,h.auth); x=(r.json().get("result")or{}).get("response",{}); rows=x.get("data")or[]
                t=[(z["identification"].get("id"),str(d.datetime.fromtimestamp(z["time"]["scheduled"]["departure"],d.timezone.utc))) for z in rows]
                print(label,r.status_code,len(rows),x.get("page"),t[:1],t[-1:])
            except Exception as e: print(label,type(e).__name__)
            await asyncio.sleep(1.5)
        for label,t in [("-30d",time.time()-30*86400),("-360d",time.time()-360*86400),("2025-08-25",1756134000)]:
            try:
                r=await live_feed_playback(h.client,LiveFeedPlaybackParams(bounding_box=BoundingBox(south=25,north=45,west=-100,east=-80),timestamp=int(t),hfreq=0),h.grpc_headers)
                l=parse_data(r.content,PlaybackResponse).unwrap().live_feed_response.flights_list; print("feed",label,len(l),[(f"{p.flightid:x}",p.callsign) for p in l[:3]])
            except Exception as e: print("feed",label,type(e).__name__,str(e)[:100])
            await asyncio.sleep(1.5)
asyncio.run(main())

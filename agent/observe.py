"""Observe the 9090 protocol without making policy decisions or motion requests."""
import argparse
import json
import socket
import time
from transport.protocol import JsonlSocket


def collect(link, samples=50, interval=.1, output=None):
    first = link.recv()
    if first is None or first.get('type') != 'observation':
        raise ValueError('expected initial observation')
    results = []
    for _ in range(samples):
        start = time.perf_counter()
        link.send(dict(v=1, type='hello', role='observer'))
        hello, obs = link.recv(), link.recv()
        if hello is None or hello.get('type') != 'hello' or obs is None or obs.get('type') != 'observation':
            raise ValueError('unexpected observation exchange')
        result = dict(observation=obs, exchange_rtt_ms=(time.perf_counter()-start)*1000)
        results.append(result)
        if output:
            output.write(json.dumps(result, allow_nan=False)+'\n');output.flush()
        time.sleep(max(0, interval-(time.perf_counter()-start)))
    return results


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host',default='127.0.0.1');parser.add_argument('--port',type=int,default=9090)
    parser.add_argument('--samples',type=int,default=50);parser.add_argument('--log',required=True)
    args=parser.parse_args()
    link=JsonlSocket(socket.create_connection((args.host,args.port),timeout=5))
    try:
        with open(args.log,'w',encoding='utf8') as output:rows=collect(link,args.samples,output=output)
        print(json.dumps(rows[-1] if rows else {},ensure_ascii=False))
    finally:link.close()

if __name__=='__main__':main()

"""Minimal evaluation-only walk-entry counters; no node callback wrapping."""
import os
OUT=os.environ.get('LDR_WALK_ENTRY_OUT')
if OUT and os.environ.get('LDR_RUN_CHILD')=='1':
 import sys,atexit,json,time,heapq,statistics,collections
 if os.environ.get('LDR_WALK_ENTRY_READER')=='python':sys.modules['ldr._native']=None
 from ldr import fingerprint as fp
 counts=[];ceilings=[];largest=[];by_type=collections.Counter();native_ns=0;handoffs=0
 if hasattr(fp,'_native_reader') and fp._native_reader is not None:
  from ldr.native_bridge import Reader
  capture=Reader.capture
  def native_capture(self,*args,**kwargs):
   global native_ns,handoffs
   start=time.perf_counter_ns()
   try:result=capture(self,*args,**kwargs)
   finally:native_ns+=time.perf_counter_ns()-start
   handoffs+=result['delegated']
   for kind,count in result['delegated_by_type'].items():by_type[kind.__module__+'.'+kind.__qualname__]+=count
   return result
  Reader.capture=native_capture
 original=fp._fingerprint_details
 def walk(value,budget,partial_ok,sketch=False):
  result=None
  try:
   result=original(value,budget,partial_ok,sketch=sketch)
   return result
  finally:
   visited=result.visited if result is not None else 0;counts.append(visited)
   frame=sys._getframe(1);function='unknown';name=None
   while frame:
    f=frame.f_locals;target=f.get('frame')
    if frame.f_code.co_filename.endswith('/ldr/tracer.py') and hasattr(target,'f_code'):
     function=target.f_code.co_qualname;name=f.get('name');role='return' if 'return_value' in f else 'receiver' if name in ('self','cls') else 'argument';break
    frame=frame.f_back
   else:role='unknown'
   row=(visited,function,role,type(value).__module__+'.'+type(value).__qualname__)
   if len(largest)<10:heapq.heappush(largest,row)
   elif row>largest[0]:heapq.heapreplace(largest,row)
   if budget.max_nodes is not None and visited>budget.max_nodes:ceilings.append(row)
 fp._fingerprint_details=walk
 def save():
  from pathlib import Path
  row={'walks':len(counts),'nodes':sum(counts),'median_nodes':statistics.median(counts) if counts else 0,'max_nodes':max(counts,default=0),'ceiling_hits':len(ceilings),'top_ceiling':sorted(ceilings,reverse=True)[:10],'largest_walks':sorted(largest,reverse=True),'handoffs':handoffs,'handoffs_by_type':by_type,'native_seconds':native_ns/1e9,'advances':'not exposed by native result','reasons':'not exposed by native result'}
  Path(OUT).write_text(json.dumps(row,indent=2))
 atexit.register(save)

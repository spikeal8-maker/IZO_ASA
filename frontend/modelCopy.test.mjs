import test from 'node:test'
import assert from 'node:assert/strict'
import { readModelBytes } from './src/creative/modelDownload.ts'
import { transformGlb, validateGlbForViewer } from './src/creative/modelTransform.ts'
function parseGlb(bytes) {
  assert.equal(bytes.readUInt32LE(0),0x46546c67)
  assert.equal(bytes.readUInt32LE(4),2);assert.equal(bytes.readUInt32LE(8),bytes.length)
  assert.equal(bytes.readUInt32LE(16),0x4e4f534a)
  const end=20+bytes.readUInt32LE(12)
  assert.equal(bytes.readUInt32LE(end+4),0x004e4942)
  assert.equal(end+8+bytes.readUInt32LE(end),bytes.length)
  return [JSON.parse(bytes.subarray(20,end)),bytes.subarray(end+8)]
}
function pack(doc,bin) {
 const json=Buffer.from(JSON.stringify(doc)), n=Math.ceil(json.length/4)*4, out=Buffer.alloc(28+n+bin.length)
 ;[0x46546c67,2,out.length,n,0x4e4f534a].forEach((v,i)=>out.writeUInt32LE(v,i*4))
 out.fill(32,20,20+n);json.copy(out,20);out.writeUInt32LE(bin.length,20+n);out.writeUInt32LE(0x004e4942,24+n);bin.copy(out,28+n)
 return Uint8Array.from(out).buffer
}
const original=Buffer.from('Z2xURgIAAACEAQAARAEAAEpTT057ImFzc2V0Ijp7InZlcnNpb24iOiIyLjAifSwic2NlbmUiOjAsInNjZW5lcyI6W3sibm9kZXMiOlswXX1dLCJub2RlcyI6W3sibWVzaCI6MH1dLCJtZXNoZXMiOlt7InByaW1pdGl2ZXMiOlt7ImF0dHJpYnV0ZXMiOnsiUE9TSVRJT04iOjB9fV19XSwiYnVmZmVycyI6W3siYnl0ZUxlbmd0aCI6MzZ9XSwiYnVmZmVyVmlld3MiOlt7ImJ1ZmZlciI6MCwiYnl0ZUxlbmd0aCI6MzZ9XSwiYWNjZXNzb3JzIjpbeyJidWZmZXJWaWV3IjowLCJjb21wb25lbnRUeXBlIjo1MTI2LCJjb3VudCI6MywidHlwZSI6IlZFQzMiLCJtaW4iOlswLDAsMF0sIm1heCI6WzEuNzUsMiwwXX1dfSAkAAAAQklOAAAA4D8AAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAA==','base64')
const stream=bytes=>new Response(new ReadableStream({start(s){
 for(let i=0;i<bytes.length;i+=7)s.enqueue(Uint8Array.from(bytes.subarray(i,i+7)))
 s.close()
}}),{headers:{'Content-Type':'model/gltf-binary'}})
test('exact candidate handles chunked input, independently verified world-space edit and reopens its export',async()=>{
 const live=await readModelBytes(stream(original),20*1024*1024,'glb')
 validateGlbForViewer(live)
 const old=Buffer.from(live).toString('hex')
 for(const [scale,yaw] of [[1.75,90],[.6,-135],[1,0]]){
  const created=Buffer.from(transformGlb(live,{scale,yaw}))
  const reopened=await readModelBytes(stream(created),20*1024*1024,'glb')
  validateGlbForViewer(reopened)
  const [a,source]=parseGlb(original),[b,copy]=parseGlb(Buffer.from(reopened)),[wrap]=b.scenes[b.scene].nodes.map(i=>b.nodes[i])
 assert.deepEqual([copy,wrap.children,wrap.scale,wrap.rotation],[source,a.scenes[a.scene].nodes,[scale,scale,scale],[0,Math.sin(yaw*Math.PI/360),0,Math.cos(yaw*Math.PI/360)]])
  assert.equal(Buffer.from(live).toString('hex'),old)
 }
})
test('export reserves a wrapper under exactly the same node ceiling used for reopening',()=>{
  const [source,bin]=parseGlb(original)
  function fixture(count){
    const doc=structuredClone(source);while(doc.nodes.length<count)doc.nodes.push({})
    return pack(doc,bin)
  }
  const changed=transformGlb(fixture(4095),{scale:1.75,yaw:90})
  assert.doesNotThrow(()=>validateGlbForViewer(changed));assert.equal(parseGlb(Buffer.from(changed))[0].nodes.length,4096)
  assert.throws(()=>transformGlb(fixture(4096),{scale:1.75,yaw:90}),/scene/)
  assert.throws(()=>validateGlbForViewer(fixture(4097)),/scene/)
})
test('a stream split into one-byte and empty chunks still loads and reopens the exact original bytes',async()=>{
 let i=0,empty=true;
 const response=new Response(new ReadableStream({pull(controller){
  if(i===original.length){controller.close();return;}
  if(empty)controller.enqueue(new Uint8Array());
  else controller.enqueue(new Uint8Array([original[i++]]));
  empty=!empty;
 }}));
 const bytes=await readModelBytes(response,20*1024*1024,'glb');
 validateGlbForViewer(bytes);
 assert.deepEqual(Buffer.from(bytes),original);
});
test('the default scene has to reference a real mesh before viewer load or copy',()=>{
 const [doc,bin]=parseGlb(original);doc.scenes.push({nodes:[1]})
 doc.nodes.push({})
 doc.scene=1
 const file=pack(doc,bin)
 assert.throws(()=>validateGlbForViewer(file),/selected scene has no mesh/)
 assert.throws(()=>transformGlb(file,{scale:1,yaw:0}),/selected scene has no mesh/)
})

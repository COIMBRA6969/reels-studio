import onnx,time; from onnx import helper as h,version_converter as vc
m=onnx.load('D:/Reels/Modelos/foto/BiRefNet_lite.onnx'); g=m.graph; new=0
for i,n in enumerate(list(g.node)):
    if n.op_type=='Conv' and n.name.endswith('atrous_conv/Conv'):
        p=n.name[:-4]; by={x.name:x for x in g.node if x.name.startswith(p)}
        off=by[p+'offset_conv/Conv']; k=list(next(a for a in n.attribute if a.name=='kernel_shape').ints)
        d=h.make_node('DeformConv',[off.input[0],n.input[1],off.output[0],'',by[p+'Mul'].output[0]],list(n.output),name=n.name+'_leve',kernel_shape=k,pads=[k[0]//2]*4,strides=[1,1],dilations=[1,1],group=1,offset_group=1)
        n.CopyFrom(d); new+=1
def limpa():
    need={o.name for o in g.output}; keep=[]
    for n in reversed(g.node):
        if any(o in need for o in n.output): keep.append(n); need.update(n.input)
    keep.reverse(); keep=[onnx.NodeProto.FromString(n.SerializeToString()) for n in keep]; del g.node[:]; g.node.extend(keep)
    ini=[i for i in g.initializer if i.name in need]; 
    if len(ini)!=len(g.initializer):
        ini=[onnx.TensorProto.FromString(i.SerializeToString()) for i in ini]; del g.initializer[:]; g.initializer.extend(ini)
limpa(); del g.value_info[:]; print('trocas',new,'nos',len(g.node))
# sobe a versao: DeformConv existe desde a 19
defs=[n for n in g.node if n.op_type=='DeformConv']; print('ops',sorted({n.op_type for n in g.node}))
def attr(n,k): return next((a for a in n.attribute if a.name==k),None)
for n in list(g.node):
    if n.op_type=='Split' and len(n.input)<2: n.attribute.append(h.make_attribute('num_outputs',len(n.output)))
    a=attr(n,'axes')
    if n.op_type.startswith('Reduce') and a is not None and n.op_type!='ReduceSum':
        nm=n.name+'_eixos'; g.initializer.append(h.make_tensor(nm,7,[len(a.ints)],list(a.ints))); n.input.append(nm); n.attribute.remove(a)
del m.opset_import[:]; m.opset_import.append(h.make_opsetid('',19)); m.ir_version=max(m.ir_version,9)
onnx.checker.check_model(m); onnx.save(m,'foto/leve/BiRefNet_lite.onnx')

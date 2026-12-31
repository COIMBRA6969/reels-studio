"""Deixa os modelos .onnx com metade do tamanho: pesos gravados em 16 bits e abertos em 32 na hora de usar.

Uso: D:\\Reels\\Ferramentas\\plugins\\audio\\Scripts\\python.exe aliviar_voz.py ORIGINAL.onnx DESTINO.onnx
"""
import sys

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

model = onnx.load(sys.argv[1])
graph, casts, keep = model.graph, [], []
for item in graph.initializer:
    if item.data_type == TensorProto.FLOAT and np.prod(item.dims) > 1024:
        values = numpy_helper.to_array(item)
        if np.abs(values).max() < 60000:
            small = numpy_helper.from_array(values.astype(np.float16), item.name + "_16")
            casts.append(helper.make_node("Cast", [small.name], [item.name], to=TensorProto.FLOAT, name=item.name + "_abre"))
            keep.append(small)
            continue
    keep.append(item)
nodes = [*casts, *graph.node]
del graph.initializer[:], graph.node[:]
graph.initializer.extend(keep)
graph.node.extend(nodes)
onnx.save(model, sys.argv[2])

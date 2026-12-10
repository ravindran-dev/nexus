"""Build a tiny ONNX model that follows the MicroDet export contract
(images -> boxes, scores). TEST FIXTURE ONLY: it does not detect anything real;
its score is a function of image brightness so the pipeline is testable end to end.
"""
import sys

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper


def build(path: str, size: int = 64) -> str:
    boxes = numpy_helper.from_array(np.array([[[4, 4, 30, 40], [6, 5, 31, 41], [40, 10, 60, 60]]], np.float32), "boxes_c")
    k = numpy_helper.from_array(np.array(8.0, np.float32), "k")
    b = numpy_helper.from_array(np.array(-2.0, np.float32), "b")
    w = numpy_helper.from_array(np.array([[[1.0], [0.9], [0.0]]], np.float32), "w")  # per-box weights, 1 class
    zero = numpy_helper.from_array(np.zeros((1, 3, 4), np.float32), "zero")
    axes = numpy_helper.from_array(np.array([1, 2, 3], np.int64), "axes")
    nodes = [
        helper.make_node("ReduceMean", ["images", "axes"], ["m"], keepdims=0),
        helper.make_node("Mul", ["m", "k"], ["mk"]),
        helper.make_node("Add", ["mk", "b"], ["z"]),
        helper.make_node("Mul", ["w", "z"], ["wz"]),
        helper.make_node("Sigmoid", ["wz"], ["scores"]),
        helper.make_node("Add", ["boxes_c", "zero"], ["boxes"]),
    ]
    g = helper.make_graph(nodes, "nexus_test_detector",
                          [helper.make_tensor_value_info("images", TensorProto.FLOAT, [1, 3, size, size])],
                          [helper.make_tensor_value_info("boxes", TensorProto.FLOAT, [1, 3, 4]),
                           helper.make_tensor_value_info("scores", TensorProto.FLOAT, [1, 3, 1])],
                          [boxes, k, b, w, zero, axes])
    m = helper.make_model(g, opset_imports=[helper.make_opsetid("", 18)])
    m.ir_version = 9
    for key, val in {"names": '["person"]', "mean": "[0,0,0]", "std": "[1,1,1]", "model_id": "nexus-test-fixture",
                     "version": "0.0.1-test"}.items():
        p = m.metadata_props.add(); p.key, p.value = key, val
    onnx.checker.check_model(m)
    onnx.save(m, path)
    return path


if __name__ == "__main__":
    print(build(sys.argv[1] if len(sys.argv) > 1 else "test_detector.onnx"))

"""TensorRT 8.x explicit-batch negation inference with checked CUDA buffers."""
import ctypes as C
from common import CUDA,Blocked,entry

def probe():
    import tensorrt as trt
    if not trt.__version__.startswith('8.'):raise Blocked('Probe implements TensorRT 8.x APIs; qualify other versions separately')
    with CUDA() as gpu:
        builder=network=config=engine=context=None
        try:
            logger=trt.Logger(trt.Logger.WARNING);builder=trt.Builder(logger)
            network=builder.create_network(1<<int(trt.NetworkDefinitionCreationFlag.EXPLICIT_BATCH))
            x=network.add_input('input',trt.float32,(1,16));y=network.add_unary(x,trt.UnaryOperation.NEG).get_output(0);y.name='output';network.mark_output(y)
            config=builder.create_builder_config();config.max_workspace_size=16*1024*1024
            engine=builder.build_engine(network,config)
            if engine is None:raise RuntimeError('TensorRT engine build failed')
            context=engine.create_execution_context()
            if context is None:raise RuntimeError('TensorRT context creation failed')
            array=C.c_float*16;a=array(*range(16));answer=array();src=gpu.alloc(C.sizeof(a));dst=gpu.alloc(C.sizeof(a))
            gpu.call('cuMemcpyHtoD_v2',src,a,C.sizeof(a));bindings=[0]*engine.num_bindings
            bindings[engine.get_binding_index('input')]=src.value;bindings[engine.get_binding_index('output')]=dst.value
            if not context.execute_v2(bindings):raise RuntimeError('TensorRT execution failed')
            gpu.call('cuCtxSynchronize');gpu.call('cuMemcpyDtoH_v2',answer,dst,C.sizeof(answer))
            if list(answer)!=[-v for v in a]:raise RuntimeError('TensorRT inference mismatch')
            result=dict(gpu.info,tensorrt=trt.__version__,output=list(answer),scope='tiny negation engine only; broader model coverage NOT_RUN')
            return result
        finally:
            # Release TensorRT resources while their CUDA context is still current.
            context=None;engine=None;config=None;network=None;builder=None
if __name__=='__main__':raise SystemExit(entry('tensorrt',probe))

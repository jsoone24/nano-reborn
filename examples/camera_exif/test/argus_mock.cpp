/* SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * For camera_test.sh: a camera behind the public Argus interfaces, so that the patched nvarguscamerasrc runs on a computer
 * without a camera, a Jetson or an NVIDIA library. It gives frames with known capture data. It shows that the element uses the
 * interfaces as the public headers describe them. It does not show how the real camera service behaves.
 *
 * MOCK_NO_METADATA=1: the stream refuses setMetadataEnable, and the frames have no metadata.
 */
#include <cstdlib>
#include <unistd.h>

#include "argus_stubs.h"
extern "C" {
#include "nvbuf_utils.h"
#include "gstnvdsbufferpool.h"
}

static bool metadata_on = false;

/* An object T with the interfaces I...: getInterface looks for the UUID. */
template <typename T, typename... I> struct Obj : T, I... {
  Interface *getInterface(const InterfaceID &id) override {
    Interface *r = nullptr;
    ((r = (!r && id == I::id()) ? static_cast<Interface *>(static_cast<I *>(this)) : r), ...);
    return r;
  }
};
template <typename T, typename... I> struct Own : Obj<T, I...> { /* the client destroys it; here it stays */
  void destroy() override {}
};

struct Mode : Stub_ISensorMode {
  Size2D<uint32_t> getResolution() const override { return Size2D<uint32_t>(1920, 1080); }
  Range<uint64_t> getFrameDurationRange() const override { return Range<uint64_t>(33333333, 1000000000); }
};
static Obj<SensorMode, Mode> mode;

struct Properties : Stub_ICameraProperties {
  const std::string &getModelName() const override {
    static const std::string n = "mock_imx219 A02";
    return n;
  }
  Status getAllSensorModes(std::vector<SensorMode *> *m) const override {
    m->assign(1, &mode);
    return STATUS_OK;
  }
};
static Obj<CameraDevice, Properties> device;

struct Meta : Stub_ICaptureMetadata {
  uint64_t n = 0;
  uint64_t getSensorTimestamp() const override { return 1000000000ull + n * 33333333ull; }
  uint64_t getSensorExposureTime() const override { return 8000000; } /* 1/125 s */
  uint32_t getSensorSensitivity() const override { return 200 + (uint32_t)n; }
  float getSensorAnalogGain() const override { return 2.5f; }
  float getIspDigitalGain() const override { return 1.25f; }
  float getSceneLux() const override { return 320.0f; }
};
static Obj<CaptureMetadata, Meta> meta;

struct Native : EGLStream::NV::IImageNativeBuffer {
  int createNvBuffer(Size2D<uint32_t>, NvBufferColorFormat, NvBufferLayout, EGLStream::NV::Rotation, Status *) const override { return 100; }
  Status copyToNvBuffer(int, EGLStream::NV::Rotation) const override { return STATUS_OK; }
};
static Obj<Image, Native> image;

struct FrameI : Stub_IFrame {
  uint64_t getNumber() const override { return meta.n; }
  uint64_t getTime() const override { return meta.n * 33333333ull; }
  Image *getImage() override { return &image; }
};
struct FrameMeta : Stub_IArgusCaptureMetadata {
  CaptureMetadata *getMetadata() const override { return metadata_on ? &meta : nullptr; }
};
static Own<Frame, FrameI, FrameMeta> frame;

struct Consumer : Stub_IFrameConsumer {
  Frame *acquireFrame(uint64_t, Status *s) override {
    usleep(5000);
    meta.n++;
    if (s)
      *s = STATUS_OK;
    return &frame;
  }
};
static Own<FrameConsumer, Consumer> consumer;
FrameConsumer *FrameConsumer::create(OutputStream *, Status *) { return &consumer; }

struct EventI : Stub_IEvent {
  EventType getEventType() const override { return EVENT_TYPE_CAPTURE_COMPLETE; }
};
static Obj<Event, EventI> event;
struct Queue : Stub_IEventQueue {
  uint32_t getSize() const override { return 1; }
  const Event *getEvent(uint32_t) const override { return &event; }
};
static Own<EventQueue, Queue> queue;

struct Stream : Stub_IEGLOutputStream {};
static Own<OutputStream, Stream> stream;
struct StreamSettings : Stub_IEGLOutputStreamSettings {
  Status setMetadataEnable(bool on) override {
    if (getenv("MOCK_NO_METADATA"))
      return STATUS_UNIMPLEMENTED;
    metadata_on = on;
    return STATUS_OK;
  }
};
static Own<OutputStreamSettings, StreamSettings> stream_settings;

static Obj<InterfaceProvider, Stub_IAutoControlSettings> control;
static Obj<InterfaceProvider, Stub_ISourceSettings> source;
struct Req : Stub_IRequest {
  InterfaceProvider *getAutoControlSettings(const AutoControlId) override { return &control; }
  InterfaceProvider *getSourceSettings() override { return &source; }
};
static Own<Request, Req, Stub_IDenoiseSettings, Stub_IEdgeEnhanceSettings> request;

struct Session : Stub_ICaptureSession {
  uint32_t capture(const Request *, uint64_t, Status *) override { static uint32_t n; return ++n; } /* 0 is an error */
  Request *createRequest(const CaptureIntent &, Status *) override { return &request; }
  OutputStreamSettings *createOutputStreamSettings(const StreamType &, Status *) override { return &stream_settings; }
  OutputStream *createOutputStream(const OutputStreamSettings *, Status *) override { return &stream; }
};
struct Events : Stub_IEventProvider {
  EventQueue *createEventQueue(const std::vector<EventType> &, Status *) override { return &queue; }
};
static Own<CaptureSession, Session, Events> session;

struct Provider : Stub_ICameraProvider {
  Status getCameraDevices(std::vector<CameraDevice *> *d) const override {
    d->assign(1, &device);
    return STATUS_OK;
  }
  CaptureSession *createCaptureSession(CameraDevice *, Status *) override { return &session; }
};
static Own<CameraProvider, Provider> provider;
CameraProvider *CameraProvider::create(Status *s) {
  if (s)
    *s = STATUS_OK;
  return &provider;
}

extern "C" {
int NvBufferGetSize(void) { return 1008; }
int NvBufferCreateEx(int *fd, NvBufferCreateParams *) { static int n = 200; *fd = n++; return 0; }
int NvBufferDestroy(int) { return 0; }
int NvBufferGetParams(int, NvBufferParams *p) { p->nv_buffer_size = 1008; return 0; }
int NvBufferTransform(int, int, NvBufferTransformParams *) { return 0; }
GstBufferPool *gst_nvds_buffer_pool_new(void) { return gst_buffer_pool_new(); }
}

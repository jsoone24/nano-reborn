/* SPDX-License-Identifier: BSD-3-Clause
 * Copyright (c) 2026 Nano Reborn contributors
 *
 * A dummy libargus for tests of nvarguscamerasrc without a camera. Written from the published libargus headers
 * (Argus/Argus.h, EGLStream/EGLStream.h). It has no code or behaviour of NVIDIA's library. It connects to mock_service.py
 * and makes numbered frames for as long as the service lives.
 *
 * MOCK_AFTER_LOSS=error (default): a call after the end of the service returns an error
 *                 block:           a call after the end of the service never returns, destroy() included (the worst case)
 * MOCK_LONG_EVENTS=N: from event N on, waitForEvents() waits its full time and does not see the end of the service
 * MOCK_IDLE_AFTER=N:  no event after frame N
 */
#include <Argus/Argus.h>
#include <EGLStream/EGLStream.h>
#include <EGLStream/NV/ImageNativeBuffer.h>
#include "argus_stubs.h"
#include <gst/gst.h>
#include <chrono>
#include <mutex>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <thread>
#include <unistd.h>
using namespace Argus;
using namespace std;

static int g_fd = -1;
static volatile bool g_idle = false;
static bool g_meta = false;
static int g_provider_n = 0;

static void say(const char *s) { fprintf(stderr, "MOCK %s\n", s); }
static bool alive()
{
  struct pollfd p = {g_fd, 0, 0};
  return g_fd >= 0 && !(poll(&p, 1, 0) > 0 && (p.revents & (POLLHUP | POLLERR)));
}
/* every call that a real client would send to the service */
static bool rpc(const char *name)
{
  if (alive())
    return true;
  const char *m = getenv("MOCK_AFTER_LOSS");
  if (m && !strcmp(m, "block")) {
    fprintf(stderr, "MOCK blocked in %s\n", name);
    for (;;) pause();
  }
  return false;
}
static bool ask(char c)     /* one request, one answer */
{
  char r;
  return send(g_fd, &c, 1, MSG_NOSIGNAL) == 1 && read(g_fd, &r, 1) == 1;
}
static void sleep_ms(int n) { this_thread::sleep_for(chrono::milliseconds(n)); }
static uint64_t now_ns() { return chrono::duration_cast<chrono::nanoseconds>(chrono::steady_clock::now().time_since_epoch()).count(); }

struct MMode : SensorMode, ISensorMode {
  Interface *getInterface(const InterfaceID &i) override { return i == IID_SENSOR_MODE ? static_cast<ISensorMode *>(this) : NULL; }
  Size2D<uint32_t> getResolution() const override { return Size2D<uint32_t>(1920, 1080); }
  Rectangle<uint32_t> getCrop() const override { return Rectangle<uint32_t>(0); }
  float getBinningFactor() const override { return 1; }
  Range<uint64_t> getExposureTimeRange() const override { return Range<uint64_t>(13000, 683709000); }
  Range<float> getHdrRatioRange() const override { return Range<float>(1); }
  Range<uint64_t> getFrameDurationRange() const override { return Range<uint64_t>(33333334, 1000000000); }
  Range<float> getAnalogGainRange() const override { return Range<float>(1, 10); }
  uint32_t getInputBitDepth() const override { return 10; }
  uint32_t getOutputBitDepth() const override { return 10; }
  SensorModeType getSensorModeType() const override { return SENSOR_MODE_TYPE_BAYER; }
  BayerPhase getBayerPhase() const override { return BAYER_PHASE_RGGB; }
  bool isBufferFormatSupported(Buffer *) const override { return true; }
} g_mode;

struct MDevice : CameraDevice, ICameraProperties {
  string s;
  Interface *getInterface(const InterfaceID &i) override { return i == IID_CAMERA_PROPERTIES ? static_cast<ICameraProperties *>(this) : NULL; }
  UUID getUUID() const override { return UUID(); }
  SensorPlacement getSensorPlacement() const override { return SENSOR_PLACEMENT_REAR_OR_BOTTOM_OR_BOTTOM_LEFT; }
  uint32_t getMaxAeRegions() const override { return 1; }
  Size2D<uint32_t> getMinAeRegionSize() const override { return Size2D<uint32_t>(1); }
  uint32_t getMaxAwbRegions() const override { return 1; }
  uint32_t getMaxAfRegions() const override { return 0; }
  Status getBasicSensorModes(vector<SensorMode *> *m) const override { m->push_back(&g_mode); return STATUS_OK; }
  Status getAllSensorModes(vector<SensorMode *> *m) const override { m->push_back(&g_mode); return STATUS_OK; }
  Status getAperturePositions(vector<int32_t> *) const override { return STATUS_OK; }
  Status getAvailableApertureFNumbers(vector<float> *) const override { return STATUS_OK; }
  Range<int32_t> getFocusPositionRange() const override { return Range<int32_t>(0); }
  Range<int32_t> getAperturePositionRange() const override { return Range<int32_t>(0); }
  Range<float> getApertureMotorSpeedRange() const override { return Range<float>(0); }
  Range<float> getIspDigitalGainRange() const override { return Range<float>(1, 256); }
  Range<float> getExposureCompensationRange() const override { return Range<float>(-2, 2); }
  const string &getModelName() const override { static const string m = "mock_imx219 A02"; return m; }
  const string &getModuleString() const override { return s; }
} g_device;

struct MEvent : Event, IEvent {
  Interface *getInterface(const InterfaceID &i) override { return i == IID_EVENT ? static_cast<IEvent *>(this) : NULL; }
  EventType getEventType() const override { return EVENT_TYPE_CAPTURE_COMPLETE; }
  uint64_t getTime() const override { return 0; }
  uint32_t getCaptureId() const override { return 0; }
} g_event;

struct MQueue : EventQueue, IEventQueue {
  uint32_t n = 0;
  Interface *getInterface(const InterfaceID &i) override { return i == IID_EVENT_QUEUE ? static_cast<IEventQueue *>(this) : NULL; }
  void destroy() override { rpc("EventQueue::destroy"); delete this; }
  Status getEventTypes(vector<EventType> *) const override { return STATUS_OK; }
  const Event *getNextEvent() override { return &g_event; }
  uint32_t getSize() const override { return n; }
  const Event *getEvent(uint32_t) const override { return &g_event; }
};

struct MSettings : OutputStreamSettings, IEGLOutputStreamSettings {
  Interface *getInterface(const InterfaceID &i) override { return i == IID_EGL_OUTPUT_STREAM_SETTINGS ? static_cast<IEGLOutputStreamSettings *>(this) : NULL; }
  void destroy() override { rpc("OutputStreamSettings::destroy"); delete this; }
  Status setPixelFormat(const PixelFormat &) override { return STATUS_OK; }
  PixelFormat getPixelFormat() const override { return PIXEL_FMT_YCbCr_420_888; }
  Status setResolution(const Size2D<uint32_t> &) override { return STATUS_OK; }
  Size2D<uint32_t> getResolution() const override { return Size2D<uint32_t>(0); }
  Status setExposureCount(uint32_t) override { return STATUS_OK; }
  uint32_t getExposureCount() const override { return 1; }
  Status setEGLDisplay(EGLDisplay) override { return STATUS_OK; }
  EGLDisplay getEGLDisplay() const override { return NULL; }
  Status setMode(const EGLStreamMode &) override { return STATUS_OK; }
  EGLStreamMode getMode() const override { return EGL_STREAM_MODE_MAILBOX; }
  Status setFifoLength(uint32_t) override { return STATUS_OK; }
  uint32_t getFifoLength() const override { return 1; }
  Status setMetadataEnable(bool on) override { g_meta = on; return STATUS_OK; }
  bool getMetadataEnable() const override { return false; }
  bool supportsOutputStreamFormat(const SensorMode *, const PixelFormat &) const override { return true; }
};

struct MStream : OutputStream, IEGLOutputStream {
  Interface *getInterface(const InterfaceID &i) override { return i == IID_EGL_OUTPUT_STREAM ? static_cast<IEGLOutputStream *>(this) : NULL; }
  void destroy() override { rpc("OutputStream::destroy"); delete this; }
  Status waitUntilConnected(uint64_t) const override { return rpc("waitUntilConnected") ? STATUS_OK : STATUS_DISCONNECTED; }
  void disconnect() override {}
  PixelFormat getPixelFormat() const override { return PIXEL_FMT_YCbCr_420_888; }
  Size2D<uint32_t> getResolution() const override { return Size2D<uint32_t>(0); }
  EGLDisplay getEGLDisplay() const override { return NULL; }
  EGLStreamKHR getEGLStream() const override { return NULL; }
};

struct MAuto : InterfaceProvider, IAutoControlSettings {
  Interface *getInterface(const InterfaceID &i) override { return i == IID_AUTO_CONTROL_SETTINGS ? static_cast<IAutoControlSettings *>(this) : NULL; }
  vector<AcRegion> v; vector<float> f;
#include "mock_auto.inc"
};
struct MSource : InterfaceProvider, ISourceSettings {
  Interface *getInterface(const InterfaceID &i) override { return i == IID_SOURCE_SETTINGS ? static_cast<ISourceSettings *>(this) : NULL; }
#include "mock_source.inc"
};
struct MRequest : Request, IRequest, IDenoiseSettings, IEdgeEnhanceSettings {
  MAuto a; MSource s;
  Interface *getInterface(const InterfaceID &i) override
  {
    if (i == IID_REQUEST) return static_cast<IRequest *>(this);
    if (i == IID_DENOISE_SETTINGS) return static_cast<IDenoiseSettings *>(this);
    if (i == IID_EDGE_ENHANCE_SETTINGS) return static_cast<IEdgeEnhanceSettings *>(this);
    return NULL;
  }
  void destroy() override { rpc("Request::destroy"); delete this; }
  Status enableOutputStream(OutputStream *) override { return STATUS_OK; }
  Status disableOutputStream(OutputStream *) override { return STATUS_OK; }
  Status clearOutputStreams() override { return STATUS_OK; }
  Status getOutputStreams(vector<OutputStream *> *) const override { return STATUS_OK; }
  InterfaceProvider *getStreamSettings(const OutputStream *) override { return NULL; }
  InterfaceProvider *getAutoControlSettings(const AutoControlId) override { return &a; }
  InterfaceProvider *getSourceSettings() override { return &s; }
  Status setClientData(uint32_t) override { return STATUS_OK; }
  uint32_t getClientData() const override { return 0; }
  Status setEnableIspStage(bool) override { return STATUS_OK; }
  bool getEnableIspStage() const override { return true; }
  Status setDenoiseMode(const DenoiseMode &) override { return STATUS_OK; }
  DenoiseMode getDenoiseMode() const override { return DENOISE_MODE_FAST; }
  Status setDenoiseStrength(float) override { return STATUS_OK; }
  float getDenoiseStrength() const override { return 0; }
  Status setEdgeEnhanceMode(const EdgeEnhanceMode &) override { return STATUS_OK; }
  EdgeEnhanceMode getEdgeEnhanceMode() const override { return EDGE_ENHANCE_MODE_FAST; }
  Status setEdgeEnhanceStrength(float) override { return STATUS_OK; }
  float getEdgeEnhanceStrength() const override { return 0; }
};

struct MSession : CaptureSession, ICaptureSession, IEventProvider {
  Interface *getInterface(const InterfaceID &i) override
  {
    if (i == IID_CAPTURE_SESSION) return static_cast<ICaptureSession *>(this);
    if (i == IID_EVENT_PROVIDER) return static_cast<IEventProvider *>(this);
    return NULL;
  }
  void destroy() override { if (rpc("CaptureSession::destroy")) say("session destroyed"); delete this; }
  Status cancelRequests() override { return rpc("cancelRequests") ? STATUS_OK : STATUS_DISCONNECTED; }
  uint32_t capture(const Request *, uint64_t, Status *) override { return rpc("capture") ? 1 : 0; }
  uint32_t captureBurst(const vector<const Request *> &, uint64_t, Status *) override { return 0; }
  uint32_t maxBurstRequests() const override { return 1; }
  Request *createRequest(const CaptureIntent &, Status *) override { return rpc("createRequest") ? new MRequest : NULL; }
  OutputStreamSettings *createOutputStreamSettings(const StreamType &, Status *) override { return rpc("createOutputStreamSettings") ? new MSettings : NULL; }
  OutputStream *createOutputStream(const OutputStreamSettings *, Status *) override { return rpc("createOutputStream") ? new MStream : NULL; }
  bool isRepeating() const override { return true; }
  Status repeat(const Request *) override { return rpc("repeat") ? STATUS_OK : STATUS_DISCONNECTED; }
  Status repeatBurst(const vector<const Request *> &) override { return STATUS_OK; }
  Range<uint32_t> stopRepeat() override { rpc("stopRepeat"); return Range<uint32_t>(0); }
  Status waitForIdle(uint64_t) const override { return rpc("waitForIdle") ? STATUS_OK : STATUS_DISCONNECTED; }
  Status getAvailableEventTypes(vector<EventType> *) const override { return STATUS_OK; }
  EventQueue *createEventQueue(const vector<EventType> &, Status *) override { return rpc("createEventQueue") ? new MQueue : NULL; }
  Status waitForEvents(const vector<EventQueue *> &, uint64_t) override { return STATUS_UNIMPLEMENTED; }
  Status waitForEvents(EventQueue *q, uint64_t timeout) override
  {
    MQueue *m = static_cast<MQueue *>(q);
    static int calls = 0;
    const char *l = getenv("MOCK_LONG_EVENTS");
    if (l && ++calls > atoi(l)) { sleep_ms(timeout / 1000000); m->n = 0; return STATUS_TIMEOUT; }
    if (!alive() || g_idle) { m->n = 0; sleep_ms(timeout / 1000000); return STATUS_TIMEOUT; }
    sleep_ms(33);
    m->n = 1;
    return STATUS_OK;
  }
};

struct MMeta : CaptureMetadata, Stub_ICaptureMetadata {
  uint64_t n;
  Interface *getInterface(const InterfaceID &i) override { return i == IID_CAPTURE_METADATA ? static_cast<ICaptureMetadata *>(this) : NULL; }
  uint64_t getSensorTimestamp() const override { return 1000000000ull + n * 33333333ull; }
  uint64_t getSensorExposureTime() const override { return 8000000; }
  uint32_t getSensorSensitivity() const override { return 200 + n; }
  float getSensorAnalogGain() const override { return 2.5f; }
  float getIspDigitalGain() const override { return 1.25f; }
  float getSceneLux() const override { return 320.0f; }
};
struct MFrame : EGLStream::Frame, EGLStream::IArgusCaptureMetadata, EGLStream::IFrame, EGLStream::Image, EGLStream::NV::IImageNativeBuffer {
  uint64_t n;
  MMeta m;
  explicit MFrame(uint64_t k) : n(k) { m.n = k; }
  CaptureMetadata *getMetadata() const override { return g_meta ? const_cast<MMeta *>(&m) : NULL; }
  Interface *getInterface(const InterfaceID &i) override
  {
    if (i == EGLStream::IID_ARGUS_CAPTURE_METADATA) return static_cast<EGLStream::IArgusCaptureMetadata *>(this);
    if (i == EGLStream::IID_FRAME) return static_cast<EGLStream::IFrame *>(this);
    if (i == EGLStream::NV::IID_IMAGE_NATIVE_BUFFER) return static_cast<EGLStream::NV::IImageNativeBuffer *>(this);
    return NULL;
  }
  void destroy() override { delete this; }
  uint64_t getNumber() const override { return n; }
  uint64_t getTime() const override { return now_ns(); }
  EGLStream::Image *getImage() override { return this; }
  int createNvBuffer(Size2D<uint32_t>, NvBufferColorFormat, NvBufferLayout, EGLStream::NV::Rotation, Status *) const override { return 1000; }
  Status copyToNvBuffer(int, EGLStream::NV::Rotation) const override { return STATUS_OK; }
};

struct MConsumer : EGLStream::FrameConsumer, EGLStream::IFrameConsumer {
  uint64_t n = 0;
  Interface *getInterface(const InterfaceID &i) override { return i == EGLStream::IID_FRAME_CONSUMER ? static_cast<EGLStream::IFrameConsumer *>(this) : NULL; }
  void destroy() override { rpc("FrameConsumer::destroy"); delete this; }
  EGLStream::Frame *acquireFrame(uint64_t timeout, Status *st) override
  {
    if (!alive()) { sleep_ms(timeout / 1000000); if (st) *st = STATUS_TIMEOUT; return NULL; }
    if (n == 0 && !ask('F')) { if (st) *st = STATUS_DISCONNECTED; return NULL; }
    if (st) *st = STATUS_OK;
    if (getenv("MOCK_IDLE_AFTER") && n + 1 >= strtoull(getenv("MOCK_IDLE_AFTER"), NULL, 10)) g_idle = true;
    return new MFrame(n++);
  }
};
EGLStream::FrameConsumer *EGLStream::FrameConsumer::create(OutputStream *, Status *) { return new MConsumer; }

struct MProvider : CameraProvider, ICameraProvider {
  string s;
  Interface *getInterface(const InterfaceID &i) override { return i == IID_CAMERA_PROVIDER ? static_cast<ICameraProvider *>(this) : NULL; }
  void destroy() override { rpc("CameraProvider::destroy"); say("provider destroyed"); }
  const string &getVersion() const override { return s; }
  const string &getVendor() const override { return s; }
  bool supportsExtension(const ExtensionName &) const override { return false; }
  Status getCameraDevices(vector<CameraDevice *> *d) const override { d->push_back(&g_device); return STATUS_OK; }
  CaptureSession *createCaptureSession(CameraDevice *, Status *) override { return rpc("createCaptureSession") && ask('S') ? new MSession : NULL; }
  CaptureSession *createCaptureSession(const vector<CameraDevice *> &, Status *) override { return NULL; }
} g_provider;
CameraProvider *CameraProvider::create(Status *)
{
  struct sockaddr_un a;
  memset(&a, 0, sizeof a);
  a.sun_family = AF_UNIX;
  strcpy(a.sun_path, NVARGUS_SOCKET_PATH);
  say("provider create");
  g_fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
  g_provider_n++;
  if (connect(g_fd, (struct sockaddr *)&a, sizeof a) != 0) { close(g_fd); g_fd = -1; return NULL; }
  return &g_provider;
}

/* the buffer functions that the plugin calls: no pixels, only success */
extern "C" {
static int g_next = 2000;
int NvBufferCreateEx(int *fd, NvBufferCreateParams *) { *fd = __atomic_fetch_add(&g_next, 1, __ATOMIC_SEQ_CST); return 0; }
int NvBufferGetParams(int, NvBufferParams *p) { static char b[4096]; p->nv_buffer = b; return 0; }
int NvBufferDestroy(int fd) { if (fd == 1000) say("frame buffer destroyed"); return 0; }
int NvBufferGetSize(void) { return 1024; }
int NvBufferTransform(int, int, NvBufferTransformParams *) { const char *m = getenv("MOCK_TRANSFORM_MS"); if (m) sleep_ms(atoi(m)); return 0; }
GstBufferPool *gst_nvds_buffer_pool_new(void) { return NULL; }
}

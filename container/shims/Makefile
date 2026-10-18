# Builds the editz shims inside the image's `shims` build stage (see ../Containerfile).
# MEDIASDK_INC holds ins_stitcher.h / ins_common.h (container/vendor/mediasdk-dev/include).
CXX ?= g++
MEDIASDK ?= /opt/MediaSDK-3.1.5-linux
METASDK ?= /opt/InsMetaDataSDK
MEDIASDK_INC ?= /usr/local/include/mediasdk
OUT ?= out
VERSION ?= 0.1.0

CXXFLAGS += -std=c++17 -O2 -Wall -Wextra -DEDITZ_SHIM_VERSION=\"$(VERSION)\" -I$(MEDIASDK_INC) -I$(METASDK)/include
MEDIA_LIBS = -L$(MEDIASDK)/lib -lMediaSDK -Wl,-rpath,$(MEDIASDK)/lib -Wl,-rpath-link,$(MEDIASDK)/lib -pthread
META_LIBS = -L$(METASDK)/lib -lInsMetaDataSDK -Wl,-rpath,$(METASDK)/lib

HEADERS = shim_common.h mediasdk_names.h
BINS = $(OUT)/ins-probe $(OUT)/ins-telemetry $(OUT)/ins-stitch-frames

all: $(BINS)

$(OUT):
	mkdir -p $(OUT)

$(OUT)/ins-probe: ins_probe.cc $(HEADERS) | $(OUT)
	$(CXX) $(CXXFLAGS) $< -o $@ $(MEDIA_LIBS)

$(OUT)/ins-telemetry: ins_telemetry.cc shim_common.h | $(OUT)
	$(CXX) $(CXXFLAGS) $< -o $@ $(META_LIBS)

$(OUT)/ins-stitch-frames: ins_stitch_frames.cc $(HEADERS) | $(OUT)
	$(CXX) $(CXXFLAGS) $< -o $@ $(MEDIA_LIBS)

clean:
	rm -rf $(OUT)

.PHONY: all clean

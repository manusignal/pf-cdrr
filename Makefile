.PHONY: build-core build-clean build wasm figures arxiv clean

PYTHON ?= python3
EXT_SUFFIX := $(shell $(PYTHON) -c "import sysconfig; print(sysconfig.get_config_var('EXT_SUFFIX'))")
PYBIND_INC := $(shell $(PYTHON) -m pybind11 --includes)
UNAME_S := $(shell uname -s)
ifeq ($(UNAME_S),Darwin)
	SHARED_FLAGS := -shared -undefined dynamic_lookup
else
	SHARED_FLAGS := -shared
endif

build: build-core build-clean

build-core:
	c++ -O3 -Wall $(SHARED_FLAGS) -std=c++17 -fPIC $(PYBIND_INC) pf_core/pf_core.cpp -o pf_core/pf_core$(EXT_SUFFIX)

build-clean:
	c++ -O3 -Wall $(SHARED_FLAGS) -std=c++17 -fPIC $(PYBIND_INC) clean_core/octi_engine.cpp -o clean_core/octi_engine$(EXT_SUFFIX)

wasm:
	em++ -O3 -std=c++17 --bind clean_core/octi_wasm.cpp \
	  -s WASM=1 -s ALLOW_MEMORY_GROWTH=1 -s MODULARIZE=1 -s EXPORT_NAME=OctiWasmModule \
	  -s ENVIRONMENT=web,node -o web_demo/octi_engine.js

figures:
	$(PYTHON) paper/generate_figures.py

arxiv:
	$(MAKE) -C paper/arxiv pdf

clean:
	rm -f pf_core/*.so clean_core/*.so
	$(MAKE) -C paper/arxiv clean

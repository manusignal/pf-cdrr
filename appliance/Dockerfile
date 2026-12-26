# PF-CDRR v4.1 Air-Gapped On-Prem Enterprise Pilot Appliance
# Standalone Zero-KiCad Apache-2.0 mode (--engine clean) works out-of-the-box with ZERO
# external volumes; optional KiCad 9.0.8 volume mount unlocks --engine pns + round-trip DRC.
FROM condaforge/miniforge3:24.11.3-0

ENV DEBIAN_FRONTEND=noninteractive \
    KICAD_ENGINE_IPC=0 \
    PYTHONUNBUFFERED=1 \
    PFCDRR_PORT=8090

RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential g++ cmake ninja-build pkg-config ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/pf-cdrr

# Copy 100% clean-room Apache-2.0 PF-CDRR v4.1 core, zero-KiCad engine, NL ECO copilot & appliance
COPY pf_core/ /opt/pf-cdrr/pf_core/
COPY clean_core/ /opt/pf-cdrr/clean_core/
COPY pf_cdrr.py cdrr_solver.py hs_router.py clean_router.py dsn_to_kicad.py specctra_eco.py eco_copilot.py ml_policy.py ml_policy_weights.json /opt/pf-cdrr/
COPY appliance/server.py /opt/pf-cdrr/appliance/server.py

# Build BOTH clean-room C++17 extensions (pf_core + octi_engine)
RUN pip install --no-cache-dir pybind11 numpy scipy && \
    EXT=$(python3 -c "import sysconfig; print(sysconfig.get_config_var('EXT_SUFFIX'))") && \
    INC=$(python3 -m pybind11 --includes) && \
    c++ -O3 -Wall -shared -std=c++17 -fPIC $INC /opt/pf-cdrr/pf_core/pf_core.cpp -o /opt/pf-cdrr/pf_core/pf_core${EXT} && \
    c++ -O3 -Wall -shared -std=c++17 -fPIC $INC /opt/pf-cdrr/clean_core/octi_engine.cpp -o /opt/pf-cdrr/clean_core/octi_engine${EXT}

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health')" || exit 1

# Run fully air-gapped (no outbound network calls required)
CMD ["python3", "/opt/pf-cdrr/appliance/server.py", "--host", "0.0.0.0", "--port", "8090"]

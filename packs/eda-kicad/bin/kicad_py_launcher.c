#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>

typedef int (*PyBytesMainFn)(int argc, char **argv);

int main(int argc, char **argv) {
    const char *lib_path = getenv("RAYLAB_LIBPYTHON312");
    if (!lib_path || lib_path[0] == '\0') {
        lib_path = "/usr/lib/x86_64-linux-gnu/libpython3.12.so.1.0";
    }

    void *handle = dlopen(lib_path, RTLD_LAZY | RTLD_GLOBAL);
    if (!handle) {
        fprintf(stderr, "kicad-py: dlopen(%s) failed: %s\n", lib_path, dlerror());
        return 127;
    }

    PyBytesMainFn py_bytes_main = (PyBytesMainFn)dlsym(handle, "Py_BytesMain");
    if (!py_bytes_main) {
        fprintf(stderr, "kicad-py: dlsym(Py_BytesMain) failed: %s\n", dlerror());
        return 126;
    }

    return py_bytes_main(argc, argv);
}

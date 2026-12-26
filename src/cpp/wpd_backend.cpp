#include <windows.h>
#include <portabledeviceapi.h>
#include <portabledevice.h>
#include <portabledevicetypes.h>
#include <propvarutil.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdint>
#include <fstream>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

namespace py = pybind11;

namespace {
struct Release { template<class T> void operator()(T* p) const { if (p) p->Release(); } };
template<class T> using com_ptr = std::unique_ptr<T, Release>;

std::wstring hr_text(HRESULT hr) {
    wchar_t* system = nullptr;
    const DWORD flags = FORMAT_MESSAGE_ALLOCATE_BUFFER | FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS;
    FormatMessageW(flags, nullptr, static_cast<DWORD>(hr), 0, reinterpret_cast<LPWSTR>(&system), 0, nullptr);
    std::wstring message = system ? system : L"Unknown Windows error";
    if (system) LocalFree(system);
    return message;
}
std::string utf8(const std::wstring& value) {
    if (value.empty()) return {};
    const int needed = WideCharToMultiByte(CP_UTF8, 0, value.data(), static_cast<int>(value.size()),
                                           nullptr, 0, nullptr, nullptr);
    if (needed <= 0) return "Windows error text unavailable";
    std::string result(static_cast<std::size_t>(needed), '\0');
    WideCharToMultiByte(CP_UTF8, 0, value.data(), static_cast<int>(value.size()),
                        result.data(), needed, nullptr, nullptr);
    return result;
}
void check(HRESULT hr, const char* operation) {
    if (FAILED(hr)) {
        char buffer[32]{};
        sprintf_s(buffer, "0x%08lX", static_cast<unsigned long>(hr));
        const auto message = utf8(hr_text(hr));
        throw std::runtime_error(std::string(operation) + " failed with HRESULT " + buffer + ": " + message);
    }
}

std::string describe_error(HRESULT hr, const char* operation) {
    char buffer[32]{};
    sprintf_s(buffer, "0x%08lX", static_cast<unsigned long>(hr));
    return std::string(operation) + " failed with HRESULT " + buffer + ": " + utf8(hr_text(hr));
}

std::wstring get_string(IPortableDeviceValues* values, REFPROPERTYKEY key) {
    LPWSTR raw = nullptr;
    HRESULT hr = values->GetStringValue(key, &raw);
    if (FAILED(hr)) return {};
    std::wstring result(raw ? raw : L"");
    CoTaskMemFree(raw);
    return result;
}

struct Device { std::wstring id; std::wstring name; };
struct PortableObject {
    std::wstring object_id;
    std::wstring parent_id;
    std::wstring name;
    bool is_folder;
    std::uint64_t size;
    std::string error;
};
struct DeviceIdBuffers {
    std::vector<LPWSTR> values;
    ~DeviceIdBuffers() { for (auto value : values) CoTaskMemFree(value); }
};

std::vector<Device> enumerate_devices() {
    com_ptr<IPortableDeviceManager> manager;
    IPortableDeviceManager* raw = nullptr;
    check(CoCreateInstance(CLSID_PortableDeviceManager, nullptr, CLSCTX_INPROC_SERVER,
                           IID_PPV_ARGS(&raw)), "Create PortableDeviceManager");
    manager.reset(raw);
    DWORD count = 0;
    check(manager->GetDevices(nullptr, &count), "Count WPD devices");
    DeviceIdBuffers ids{std::vector<LPWSTR>(count, nullptr)};
    check(manager->GetDevices(ids.values.data(), &count), "Enumerate WPD devices");
    std::vector<Device> result;
    result.reserve(count);
    for (DWORD i = 0; i < count; ++i) {
        if (!ids.values[i]) continue;
        DWORD chars = 0;
        manager->GetDeviceFriendlyName(ids.values[i], nullptr, &chars);
        std::vector<wchar_t> name(std::max<DWORD>(chars, 2));
        if (FAILED(manager->GetDeviceFriendlyName(ids.values[i], name.data(), &chars))) name[0] = L'\0';
        result.push_back({ids.values[i], name.data()});
    }
    return result;
}

// Keep COM initialized until every interface has been released, including
// when the session constructor fails during Open or Content.
struct ComApartment {
    HRESULT init = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    ComApartment() {
        if (init != RPC_E_CHANGED_MODE) check(init, "Initialize COM STA");
    }
    ~ComApartment() { if (SUCCEEDED(init)) CoUninitialize(); }
};

// Ask the WPD driver for storage IDs without enumerating every root object.
// Some MTP providers only implement EnumObjects, so keep that fallback.
std::vector<std::wstring> storage_ids(IPortableDevice* device) {
    IPortableDeviceCapabilities* raw_caps = nullptr;
    HRESULT hr = device->Capabilities(&raw_caps);
    com_ptr<IPortableDeviceCapabilities> caps(raw_caps);
    if (hr == HRESULT_FROM_WIN32(ERROR_OPERATION_ABORTED)) check(hr, "Open WPD capabilities");
    if (FAILED(hr) || !caps) return {};

    IPortableDevicePropVariantCollection* raw_ids = nullptr;
    hr = caps->GetFunctionalObjects(WPD_FUNCTIONAL_CATEGORY_STORAGE, &raw_ids);
    com_ptr<IPortableDevicePropVariantCollection> ids(raw_ids);
    if (hr == HRESULT_FROM_WIN32(ERROR_OPERATION_ABORTED)) check(hr, "List WPD storage");
    if (FAILED(hr) || !ids) return {};

    DWORD count = 0;
    check(ids->GetCount(&count), "Count WPD storage objects");
    std::vector<std::wstring> result;
    for (DWORD i = 0; i < count; ++i) {
        PROPVARIANT value{};
        check(ids->GetAt(i, &value), "Read WPD storage ID");
        const bool valid = value.vt == VT_LPWSTR && value.pwszVal && *value.pwszVal;
        if (valid) result.emplace_back(value.pwszVal);
        PropVariantClear(&value);
        if (!valid) return {};
    }
    return result;
}

class Session {
public:
    explicit Session(const std::wstring& device_id, bool read_only) {
        py::gil_scoped_release release;
        IPortableDevice* device = nullptr;
        // This session is created on a COM STA worker thread. Microsoft recommends
        // the free-threaded marshaler variant for STA callers to avoid interface
        // pointer marshaling overhead in WPD calls.
        check(CoCreateInstance(CLSID_PortableDeviceFTM, nullptr, CLSCTX_INPROC_SERVER,
                               IID_PPV_ARGS(&device)), "Create WPD device");
        device_.reset(device);
        IPortableDeviceValues* client = nullptr;
        check(CoCreateInstance(CLSID_PortableDeviceValues, nullptr, CLSCTX_INPROC_SERVER,
                               IID_PPV_ARGS(&client)), "Create client values");
        com_ptr<IPortableDeviceValues> values(client);
        check(values->SetStringValue(WPD_CLIENT_NAME, L"USB Turbo Transfer"), "Set client name");
        check(values->SetUnsignedIntegerValue(WPD_CLIENT_MAJOR_VERSION, 1), "Set client major version");
        check(values->SetUnsignedIntegerValue(WPD_CLIENT_MINOR_VERSION, 0), "Set client minor version");
        check(values->SetUnsignedIntegerValue(WPD_CLIENT_REVISION, 0), "Set client revision");
        check(values->SetUnsignedIntegerValue(WPD_CLIENT_DESIRED_ACCESS,
                                             read_only ? GENERIC_READ : (GENERIC_READ | GENERIC_WRITE)),
              "Set WPD access");
        check(values->SetUnsignedIntegerValue(WPD_CLIENT_SHARE_MODE,
                                             FILE_SHARE_READ | FILE_SHARE_WRITE),
              "Set WPD shared access");
        check(values->SetUnsignedIntegerValue(WPD_CLIENT_SECURITY_QUALITY_OF_SERVICE, SECURITY_IMPERSONATION), "Set client QoS");
        check(device_->Open(device_id.c_str(), values.get()), "Open WPD device (unlock the phone and select File transfer)");
        IPortableDeviceContent* content = nullptr;
        check(device_->Content(&content), "Open WPD content");
        content_.reset(content);
    }
    ~Session() {
        content_.reset();
        if (device_) device_->Close();
    }

    std::vector<PortableObject> children(const std::wstring& parent) {
        py::gil_scoped_release release;
        std::vector<std::wstring> storages;
        if (parent == WPD_DEVICE_OBJECT_ID) storages = storage_ids(device_.get());
        com_ptr<IEnumPortableDeviceObjectIDs> ids;
        if (storages.empty()) {
            IEnumPortableDeviceObjectIDs* enumeration = nullptr;
            check(content_->EnumObjects(0, parent.c_str(), nullptr, &enumeration), "Enumerate WPD objects");
            ids.reset(enumeration);
        }
        IPortableDeviceProperties* properties = nullptr;
        check(content_->Properties(&properties), "Get WPD properties");
        com_ptr<IPortableDeviceProperties> props(properties);
        IPortableDeviceKeyCollection* keys = nullptr;
        check(CoCreateInstance(CLSID_PortableDeviceKeyCollection, nullptr, CLSCTX_INPROC_SERVER,
                               IID_PPV_ARGS(&keys)), "Create property key collection");
        com_ptr<IPortableDeviceKeyCollection> key_collection(keys);
        check(key_collection->Add(WPD_OBJECT_NAME), "Request object name");
        if (parent == WPD_DEVICE_OBJECT_ID) {
            check(key_collection->Add(WPD_FUNCTIONAL_OBJECT_CATEGORY), "Request WPD category");
        }
        check(key_collection->Add(WPD_OBJECT_CONTENT_TYPE), "Request object type");
        check(key_collection->Add(WPD_OBJECT_SIZE), "Request object size");
        std::vector<PortableObject> result;
        auto storage = storages.begin();
        while (ids || storage != storages.end()) {
            std::wstring id;
            if (ids) {
                LPWSTR object_id = nullptr;
                DWORD fetched = 0;
                HRESULT hr = ids->Next(1, &object_id, &fetched);
                std::unique_ptr<wchar_t, decltype(&CoTaskMemFree)> owned_id(object_id, CoTaskMemFree);
                check(hr, "Read object ID");
                if (fetched == 0) break;
                if (!object_id) throw std::runtime_error("WPD returned an empty object ID");
                id = object_id;
            } else {
                id = *storage++;
            }
            IPortableDeviceValues* object_values = nullptr;
            const HRESULT property_hr = props->GetValues(id.c_str(), key_collection.get(), &object_values);
            if (property_hr == HRESULT_FROM_WIN32(ERROR_OPERATION_ABORTED))
                check(property_hr, "Read WPD object properties");
            if (FAILED(property_hr)) {
                result.push_back({std::move(id), parent, L"<properties unavailable>", false, 0,
                                  describe_error(property_hr, "Read WPD object properties")});
                continue;
            }
            com_ptr<IPortableDeviceValues> values(object_values);
            std::wstring name = get_string(values.get(), WPD_OBJECT_NAME);
            GUID category{};
            if (parent == WPD_DEVICE_OBJECT_ID &&
                SUCCEEDED(values->GetGuidValue(WPD_FUNCTIONAL_OBJECT_CATEGORY, &category)) &&
                !IsEqualGUID(category, WPD_FUNCTIONAL_CATEGORY_STORAGE)) continue;
            GUID content_type{};
            bool is_folder = (parent == WPD_DEVICE_OBJECT_ID) ||
                             (SUCCEEDED(values->GetGuidValue(WPD_OBJECT_CONTENT_TYPE, &content_type)) &&
                              IsEqualGUID(content_type, WPD_CONTENT_TYPE_FOLDER));
            ULONGLONG size = 0;
            values->GetUnsignedLargeIntegerValue(WPD_OBJECT_SIZE, &size);
            result.push_back({std::move(id), parent, std::move(name), is_folder, size, {}});
        }
        return result;
    }

    com_ptr<IPortableDeviceValues> read_property(const std::wstring& id, REFPROPERTYKEY key) {
        IPortableDeviceProperties* properties = nullptr;
        check(content_->Properties(&properties), "Get WPD properties");
        com_ptr<IPortableDeviceProperties> props(properties);
        IPortableDeviceKeyCollection* keys = nullptr;
        check(CoCreateInstance(CLSID_PortableDeviceKeyCollection, nullptr, CLSCTX_INPROC_SERVER,
                               IID_PPV_ARGS(&keys)), "Create property key collection");
        com_ptr<IPortableDeviceKeyCollection> key_collection(keys);
        check(key_collection->Add(key), "Request WPD property");
        IPortableDeviceValues* raw = nullptr;
        check(props->GetValues(id.c_str(), key_collection.get(), &raw), "Get WPD property");
        return com_ptr<IPortableDeviceValues>(raw);
    }

    std::uint64_t object_size(const std::wstring& object_id) {
        auto values = read_property(object_id, WPD_OBJECT_SIZE);
        ULONGLONG size = 0;
        check(values->GetUnsignedLargeIntegerValue(WPD_OBJECT_SIZE, &size), "Read object size");
        return size;
    }

    std::uint64_t free_space(std::wstring id) {
        // Follow the selected folder, never substitute the first storage.
        std::vector<std::wstring> visited;
        while (!id.empty() && id != WPD_DEVICE_OBJECT_ID) {
            if (std::find(visited.begin(), visited.end(), id) != visited.end())
                throw std::runtime_error("Cyclic WPD folder hierarchy");
            visited.push_back(id);
            auto values = read_property(id, WPD_OBJECT_PARENT_ID);
            auto parent = get_string(values.get(), WPD_OBJECT_PARENT_ID);
            if (parent == WPD_DEVICE_OBJECT_ID) {
                auto storage = read_property(id, WPD_STORAGE_FREE_SPACE_IN_BYTES);
                ULONGLONG bytes = 0;
                check(storage->GetUnsignedLargeIntegerValue(WPD_STORAGE_FREE_SPACE_IN_BYTES, &bytes),
                      "Read WPD storage free space");
                if (bytes == ~0ULL) throw std::runtime_error("Unknown WPD storage free space");
                return bytes;
            }
            id = std::move(parent);
        }
        throw std::runtime_error("Cannot identify the destination storage");
    }

    std::wstring create_folder(const std::wstring& parent, const std::wstring& name) {
        IPortableDeviceValues* raw = nullptr;
        check(CoCreateInstance(CLSID_PortableDeviceValues, nullptr, CLSCTX_INPROC_SERVER,
                               IID_PPV_ARGS(&raw)), "Create folder properties");
        com_ptr<IPortableDeviceValues> values(raw);
        check(values->SetStringValue(WPD_OBJECT_PARENT_ID, parent.c_str()), "Set folder parent");
        check(values->SetStringValue(WPD_OBJECT_NAME, name.c_str()), "Set folder name");
        check(values->SetGuidValue(WPD_OBJECT_CONTENT_TYPE, WPD_CONTENT_TYPE_FOLDER), "Set folder content type");
        check(values->SetGuidValue(WPD_OBJECT_FORMAT, WPD_OBJECT_FORMAT_PROPERTIES_ONLY), "Set folder format");
        LPWSTR object_id = nullptr;
        check(content_->CreateObjectWithPropertiesOnly(values.get(), &object_id), "Create remote folder");
        std::wstring result(object_id ? object_id : L"");
        CoTaskMemFree(object_id);
        return result;
    }

    std::wstring upload(const std::wstring& parent, const std::wstring& remote_name,
                        const std::wstring& local_path, std::uint64_t size, std::size_t chunk_size,
                        const py::function& progress) {
        IPortableDeviceValues* raw = nullptr;
        check(CoCreateInstance(CLSID_PortableDeviceValues, nullptr, CLSCTX_INPROC_SERVER,
                               IID_PPV_ARGS(&raw)), "Create file properties");
        com_ptr<IPortableDeviceValues> values(raw);
        check(values->SetStringValue(WPD_OBJECT_PARENT_ID, parent.c_str()), "Set file parent");
        check(values->SetStringValue(WPD_OBJECT_NAME, remote_name.c_str()), "Set file name");
        check(values->SetGuidValue(WPD_OBJECT_CONTENT_TYPE, WPD_CONTENT_TYPE_GENERIC_FILE), "Set file content type");
        check(values->SetGuidValue(WPD_OBJECT_FORMAT, WPD_OBJECT_FORMAT_UNSPECIFIED), "Set file format");
        check(values->SetUnsignedLargeIntegerValue(WPD_OBJECT_SIZE, size), "Set file size");
        IStream* stream_raw = nullptr;
        DWORD optimal = 0;
        check(content_->CreateObjectWithPropertiesAndData(values.get(), &stream_raw, &optimal, nullptr), "Create remote data stream");
        com_ptr<IStream> stream(stream_raw);
        std::ifstream input(local_path, std::ios::binary);
        if (!input) { stream->Revert(); throw std::runtime_error("Cannot open local source file"); }
        std::vector<char> buffer(std::max<std::size_t>(chunk_size, 64 * 1024));
        std::uint64_t total = 0;
        try {
            while (input) {
                input.read(buffer.data(), static_cast<std::streamsize>(buffer.size()));
                const auto got = input.gcount();
                if (got <= 0) break;
                ULONG offset = 0;
                const auto required = static_cast<ULONG>(got);
                while (offset < required) {
                    ULONG written = 0;
                    check(stream->Write(buffer.data() + offset, required - offset, &written), "Write WPD stream");
                    if (!written) throw std::runtime_error("WPD stream returned a zero-byte write");
                    offset += written;
                    { py::gil_scoped_acquire acquire; progress(total + offset); }
                }
                total += offset;
            }
            if (!input.eof() || total != size) throw std::runtime_error("Local file read failed or changed during transfer");
            IPortableDeviceDataStream* data_raw = nullptr;
            check(stream->QueryInterface(IID_PPV_ARGS(&data_raw)), "Get WPD data stream");
            com_ptr<IPortableDeviceDataStream> data(data_raw);
            check(data->Commit(STGC_DEFAULT), "Commit WPD file");
            LPWSTR object_id = nullptr;
            check(data->GetObjectID(&object_id), "Get committed object ID");
            std::wstring result(object_id ? object_id : L"");
            CoTaskMemFree(object_id);
            return result;
        } catch (...) {
            stream->Revert();
            throw;
        }
    }

    std::uint64_t download(const std::wstring& object_id, const std::wstring& local_path,
                           std::size_t chunk_size, const py::function& progress) {
        IPortableDeviceResources* resources_raw = nullptr;
        check(content_->Transfer(&resources_raw), "Open WPD resources");
        com_ptr<IPortableDeviceResources> resources(resources_raw);
        IStream* stream_raw = nullptr;
        DWORD optimal = 0;
        check(resources->GetStream(object_id.c_str(), WPD_RESOURCE_DEFAULT, STGM_READ, &optimal, &stream_raw), "Open WPD object stream");
        com_ptr<IStream> stream(stream_raw);
        std::ofstream output(local_path, std::ios::binary | std::ios::trunc);
        if (!output) throw std::runtime_error("Cannot create local destination file");
        std::vector<char> buffer(std::max<std::size_t>(chunk_size, 64 * 1024));
        std::uint64_t total = 0;
        while (true) {
            ULONG read = 0;
            check(stream->Read(buffer.data(), static_cast<ULONG>(buffer.size()), &read), "Read WPD stream");
            if (!read) break;
            output.write(buffer.data(), read);
            if (!output) throw std::runtime_error("Local file write failed");
            total += read;
            { py::gil_scoped_acquire acquire; progress(total); }
        }
        output.flush();
        if (!output) throw std::runtime_error("Could not flush local file");
        return total;
    }

    void rename(const std::wstring& object_id, const std::wstring& name) {
        IPortableDeviceValues* raw = nullptr;
        check(CoCreateInstance(CLSID_PortableDeviceValues, nullptr, CLSCTX_INPROC_SERVER,
                               IID_PPV_ARGS(&raw)), "Create rename properties");
        com_ptr<IPortableDeviceValues> values(raw);
        check(values->SetStringValue(WPD_OBJECT_NAME, name.c_str()), "Set new object name");
        IPortableDeviceProperties* props_raw = nullptr;
        check(content_->Properties(&props_raw), "Get properties interface");
        com_ptr<IPortableDeviceProperties> props(props_raw);
        IPortableDeviceValues* results_raw = nullptr;
        check(props->SetValues(object_id.c_str(), values.get(), &results_raw), "Rename WPD object");
        com_ptr<IPortableDeviceValues> results(results_raw);
        HRESULT property_hr = S_OK;
        if (results) results->GetErrorValue(WPD_OBJECT_NAME, &property_hr);
        check(property_hr, "Apply remote name");
    }

    void remove(const std::wstring& object_id) {
        IPortableDevicePropVariantCollection* raw = nullptr;
        check(CoCreateInstance(CLSID_PortableDevicePropVariantCollection, nullptr, CLSCTX_INPROC_SERVER,
                               IID_PPV_ARGS(&raw)), "Create delete ID collection");
        com_ptr<IPortableDevicePropVariantCollection> ids(raw);
        PROPVARIANT value; PropVariantInit(&value);
        value.vt = VT_LPWSTR;
        value.pwszVal = const_cast<LPWSTR>(object_id.c_str());
        check(ids->Add(&value), "Add object to delete collection");
        IPortableDevicePropVariantCollection* results_raw = nullptr;
        check(content_->Delete(PORTABLE_DEVICE_DELETE_NO_RECURSION, ids.get(), &results_raw), "Delete WPD object");
        if (results_raw) results_raw->Release();
    }

private:
    ComApartment apartment_;
    com_ptr<IPortableDevice> device_;
    com_ptr<IPortableDeviceContent> content_;
};
}

PYBIND11_MODULE(_wpd_backend, module) {
    module.doc() = "Windows Portable Devices (WPD) native backend";
    module.def("enumerate_devices", [] {
        HRESULT init = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
        if (FAILED(init) && init != RPC_E_CHANGED_MODE) check(init, "Initialize COM");
        const bool uninitialize = SUCCEEDED(init);
        try {
            std::vector<Device> devices;
            { py::gil_scoped_release release; devices = enumerate_devices(); }
            py::list result;
            for (const auto& item : devices) result.append(py::make_tuple(item.id, item.name));
            if (uninitialize) CoUninitialize();
            return result;
        } catch (...) { if (uninitialize) CoUninitialize(); throw; }
    });
    py::class_<Session>(module, "Session")
        .def(py::init<const std::wstring&, bool>(), py::arg("device_id"), py::arg("read_only") = false)
        .def("children", [](Session& session, const std::wstring& parent) {
            const auto objects = session.children(parent);
            py::list result;
            for (const auto& object : objects) {
                py::dict entry;
                entry["object_id"] = object.object_id;
                entry["parent_id"] = object.parent_id;
                entry["name"] = object.name;
                entry["kind"] = !object.error.empty() ? "unsupported" : (object.is_folder ? "directory" : "file");
                entry["size"] = object.size;
                if (!object.error.empty()) entry["error"] = object.error;
                result.append(std::move(entry));
            }
            return result;
        })
        .def("free_space", &Session::free_space, py::call_guard<py::gil_scoped_release>())
        .def("object_size", &Session::object_size, py::call_guard<py::gil_scoped_release>())
        .def("create_folder", &Session::create_folder, py::call_guard<py::gil_scoped_release>())
        .def("upload", &Session::upload, py::arg("parent"), py::arg("remote_name"), py::arg("local_path"),
             py::arg("size"), py::arg("chunk_size") = 1024 * 1024,
             py::arg("progress") = py::cpp_function([](std::uint64_t) {}),
             py::call_guard<py::gil_scoped_release>())
        .def("download", &Session::download, py::arg("object_id"), py::arg("local_path"),
             py::arg("chunk_size") = 1024 * 1024,
             py::arg("progress") = py::cpp_function([](std::uint64_t) {}),
             py::call_guard<py::gil_scoped_release>())
        .def("rename", &Session::rename, py::call_guard<py::gil_scoped_release>())
        .def("remove", &Session::remove, py::call_guard<py::gil_scoped_release>());
}

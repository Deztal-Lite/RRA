// SPDX-License-Identifier: MIT
// Isolated DirectX 12 worker. Uses only AMD's signed API loader and public headers.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define _WINDOWS
#include <windows.h>
#include <dxgi1_6.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <algorithm>
#include <cmath>
#include <iomanip>
#include <cstring>
#include <memory>
#include <thread>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>
#include "api/include/ffx_api_loader.h"
#include "api/include/dx12/ffx_api_dx12.h"
#include "upscalers/include/ffx_upscale.h"
using Microsoft::WRL::ComPtr;
using namespace std;

static void check(long code,const char* stage) {
    if(code) {
        ostringstream s;
        s<<stage<<" (0x"<<hex<<unsigned(code)<<")";
        throw runtime_error(s.str());
    }
}
static void require(bool ok,const char* msg) { if(!ok) throw runtime_error(msg); }
static string utf8(const wchar_t* text) {
    int n=WideCharToMultiByte(CP_UTF8,0,text,-1,nullptr,0,nullptr,nullptr);
    if(n<=1) return "";
    string s(n,0);
    WideCharToMultiByte(CP_UTF8,0,text,-1,s.data(),n,nullptr,nullptr);
    s.pop_back();
    replace_if(s.begin(),s.end(),[](unsigned char ch){return ch<32;},' ');
    return s;
}
static void message(uint32_t t,const wchar_t* msg) {
    if(msg) cerr<<"FSR "<<t<<" "<<utf8(msg)<<endl;
}

struct Runtime {
    ComPtr<IDXGIAdapter3> gpu;
    ComPtr<ID3D12Device> device;
    ffxFunctions api{};
    ffxContext context=nullptr;
    uint64_t providerId=0;
    unsigned w,h,W,H;
    Runtime(unsigned x,unsigned y,unsigned X,unsigned Y):w(x),h(y),W(X),H(Y){}
    ~Runtime() { if(context) api.DestroyContext(&context,nullptr); }
    void start(const string& mode) {
        ComPtr<IDXGIFactory6> factory;
        check(CreateDXGIFactory2(0,IID_PPV_ARGS(&factory)),"DXGI");
        DXGI_ADAPTER_DESC1 desc{};
        for(unsigned i=0;;++i) {
            ComPtr<IDXGIAdapter3> a;
            auto hr=factory->EnumAdapterByGpuPreference(i,DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE,IID_PPV_ARGS(&a));
            if(hr==DXGI_ERROR_NOT_FOUND) break;
            check(hr,"enumerate");
            check(a->GetDesc1(&desc),"adapter");
            if(desc.Flags&DXGI_ADAPTER_FLAG_SOFTWARE) continue;
            if(SUCCEEDED(D3D12CreateDevice(a.Get(),D3D_FEATURE_LEVEL_12_0,IID_PPV_ARGS(&device)))) {
                gpu=a;
                break;
            }
        }
        require(gpu.Get()!=nullptr,"no hardware DX12 adapter");
        D3D12_FEATURE_DATA_SHADER_MODEL sm{D3D_SHADER_MODEL_6_7};
        if(FAILED(device->CheckFeatureSupport(D3D12_FEATURE_SHADER_MODEL,&sm,sizeof(sm)))) sm.HighestShaderModel=D3D_SHADER_MODEL_5_1;
        cout<<"GPU\t"<<utf8(desc.Description)<<"\t"<<hex<<sm.HighestShaderModel<<dec<<endl;
        wchar_t path[32768];
        DWORD len=GetModuleFileNameW(nullptr,path,32768);
        require(len && len<32768,"helper path");
        wstring dir(path,len);
        dir.resize(dir.find_last_of(L"\\/")+1);
        require(SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_APPLICATION_DIR|LOAD_LIBRARY_SEARCH_SYSTEM32),"dll directory");
        HMODULE module=LoadLibraryExW((dir+L"amd_fidelityfx_loader_dx12.dll").c_str(),nullptr,
                                     LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR|LOAD_LIBRARY_SEARCH_SYSTEM32);
        require(module!=nullptr,"AMD loader missing");
        ffxLoadFunctions(&api,module);
        require(api.CreateContext && api.DestroyContext && api.Dispatch && api.Query && api.Configure,"AMD exports");
        uint64_t count=0;
        ffxQueryDescGetVersions query{{FFX_API_QUERY_DESC_TYPE_GET_VERSIONS},FFX_API_CREATE_CONTEXT_DESC_TYPE_UPSCALE,
                                      device.Get(),&count};
        check(api.Query(nullptr,&query.header),"enumerate versions");
        require(count>0 && count<=64,"no compatible AMD upscaler");
        vector<uint64_t> ids(count);
        vector<const char*> names(count);
        query.versionIds=ids.data();
        query.versionNames=names.data();
        check(api.Query(nullptr,&query.header),"version names");
        require(count<=ids.size(),"version count changed");
        ffxOverrideVersion pin{{FFX_API_DESC_TYPE_OVERRIDE_VERSION}};
        for(size_t i=0;i<count;i++) {
            require(names[i]!=nullptr,"invalid version metadata");
            cout<<"OPTION\t"<<names[i]<<"\t"<<ids[i]<<endl;
            string name=names[i];
            if(!pin.versionId && ((mode=="FSR31" && name.rfind("3.1.",0)==0) ||
                                  (mode=="FSR41" && name.rfind("4.1.",0)==0))) pin.versionId=ids[i];
        }
        require(mode=="AUTO" || pin.versionId,"requested provider unavailable");
        bind(pin.versionId);
    }
    void bind(uint64_t id) {
        ffxOverrideVersion pin{{FFX_API_DESC_TYPE_OVERRIDE_VERSION},id};
        ffxCreateBackendDX12Desc dx{{FFX_API_CREATE_CONTEXT_DESC_TYPE_BACKEND_DX12,
                                      pin.versionId?&pin.header:nullptr},device.Get()};
        ffxCreateContextDescUpscaleVersion ver{{FFX_API_CREATE_CONTEXT_DESC_TYPE_UPSCALE_VERSION,&dx.header},FFX_UPSCALER_VERSION};
        ffxCreateContextDescUpscale create{{FFX_API_CREATE_CONTEXT_DESC_TYPE_UPSCALE,&ver.header},
            FFX_UPSCALE_ENABLE_HIGH_DYNAMIC_RANGE|FFX_UPSCALE_ENABLE_AUTO_EXPOSURE,{w,h},{W,H},message};
        FfxApiEffectMemoryUsage predicted{};
        ffxQueryDescUpscaleGetGPUMemoryUsageV2 memory{{FFX_API_QUERY_DESC_TYPE_UPSCALE_GPU_MEMORY_USAGE_V2,
            pin.versionId?&pin.header:nullptr},device.Get(),{w,h},{W,H},create.flags,&predicted};
        if(api.Query(nullptr,&memory.header)) predicted={};
        DXGI_QUERY_VIDEO_MEMORY_INFO budget{};
        if(!providerId && SUCCEEDED(gpu->QueryVideoMemoryInfo(0,DXGI_MEMORY_SEGMENT_GROUP_LOCAL,&budget)) && budget.Budget) {
            uint64_t available=budget.Budget-std::min(budget.Budget,budget.CurrentUsage);
            uint64_t external=uint64_t(w)*h*16+uint64_t(W)*H*8+(256ull<<20);
            require(available>=external && available-external>=predicted.totalUsageInBytes,"DX12 GPU budget too low");
        }
        check(api.CreateContext(&context,&create.header,nullptr),"create upscaler");
        ffxQueryGetProviderVersion actual{{FFX_API_QUERY_DESC_TYPE_GET_PROVIDER_VERSION}};
        check(api.Query(&context,&actual.header),"query active provider");
        require(actual.versionName && actual.versionId,"unverified provider");
        require(!pin.versionId || pin.versionId==actual.versionId,"provider mismatch");
        if(!providerId) cout<<"BOUND\t"<<actual.versionName<<"\t"<<actual.versionId<<endl;
        providerId=actual.versionId;
        string version=actual.versionName;
        require(version.rfind("4.1.",0)==0 || version.rfind("3.1.",0)==0,"unqualified provider");
    }
    void memory() {
        DXGI_QUERY_VIDEO_MEMORY_INFO stats{};
        gpu->QueryVideoMemoryInfo(0,DXGI_MEMORY_SEGMENT_GROUP_LOCAL,&stats);
        MEMORYSTATUSEX ram{sizeof(ram)};
        GlobalMemoryStatusEx(&ram);
        cout<<"MEM\t"<<ram.ullAvailPhys<<"\t"<<stats.Budget<<"\t"<<stats.CurrentUsage<<endl;
    }
    int phases=0;
    void jitter(int index) {
        float x=0,y=0;
        ffxQueryDescUpscaleGetJitterOffset j{{FFX_API_QUERY_DESC_TYPE_UPSCALE_GETJITTEROFFSET},
                                            index%phases,phases,&x,&y};
        check(api.Query(&context,&j.header),"jitter offset");
        require(isfinite(x)&&isfinite(y)&&abs(x)<=.51f&&abs(y)<=.51f,"bad jitter");
        cout<<"JITTER\t"<<setprecision(9)<<x<<"\t"<<y<<endl;
    }
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> allocator;
    ComPtr<ID3D12GraphicsCommandList> list;
    ComPtr<ID3D12Fence> fence;
    unique_ptr<void,decltype(&CloseHandle)> event{nullptr,CloseHandle};
    unique_ptr<void,decltype(&CloseHandle)> mapping{nullptr,CloseHandle};
    unique_ptr<void,decltype(&UnmapViewOfFile)> shared{nullptr,UnmapViewOfFile};
    uint64_t serial=0;
    struct Plane {
        ComPtr<ID3D12Resource> tex,buffer;
        D3D12_PLACED_SUBRESOURCE_FOOTPRINT layout{};
        UINT64 row=0,size=0;
        unsigned height=0;
        size_t offset=0;
    } inputs[3], output;
    void setup(Plane& p, unsigned x,unsigned y,DXGI_FORMAT fmt,unsigned bpp,size_t offset,bool target=false) {
        p.height=y;
        p.offset=offset;
        D3D12_HEAP_PROPERTIES heap{};
        heap.Type=D3D12_HEAP_TYPE_DEFAULT;
        heap.CreationNodeMask=heap.VisibleNodeMask=1;
        D3D12_RESOURCE_DESC tex{};
        tex.Dimension=D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        tex.Width=x;tex.Height=y;tex.DepthOrArraySize=tex.MipLevels=1;
        tex.Format=fmt;tex.SampleDesc.Count=1;
        if(target) tex.Flags=D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        check(device->CreateCommittedResource(&heap,D3D12_HEAP_FLAG_NONE,&tex,
                target?D3D12_RESOURCE_STATE_UNORDERED_ACCESS:D3D12_RESOURCE_STATE_COPY_DEST,
                nullptr,IID_PPV_ARGS(&p.tex)),"texture");
        UINT rows=0;
        device->GetCopyableFootprints(&tex,0,1,0,&p.layout,&rows,&p.row,&p.size);
        require(rows==y && p.row==x*bpp && p.layout.Footprint.RowPitch>=p.row,"texture layout");
        heap.Type=target?D3D12_HEAP_TYPE_READBACK:D3D12_HEAP_TYPE_UPLOAD;
        D3D12_RESOURCE_DESC buf{};
        buf.Dimension=D3D12_RESOURCE_DIMENSION_BUFFER;
        buf.Width=p.size;buf.Height=1;buf.DepthOrArraySize=buf.MipLevels=1;
        buf.SampleDesc.Count=1;buf.Layout=D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        check(device->CreateCommittedResource(&heap,D3D12_HEAP_FLAG_NONE,&buf,
                target?D3D12_RESOURCE_STATE_COPY_DEST:D3D12_RESOURCE_STATE_GENERIC_READ,
                nullptr,IID_PPV_ARGS(&p.buffer)),"staging buffer");
    }
    void prepare(const string& name) {
        require(name.rfind("RRA_",0)==0 && name.size()==36 &&
                name.find_first_not_of("0123456789abcdef",4)==string::npos,"mapping name");
        size_t in=size_t(w)*h,out=size_t(W)*H;
        mapping.reset(OpenFileMappingA(FILE_MAP_WRITE|FILE_MAP_READ,FALSE,name.c_str()));
        require(bool(mapping),"open shared pixels");
        shared.reset(MapViewOfFile(mapping.get(),FILE_MAP_WRITE|FILE_MAP_READ,0,0,in*16+out*8));
        require(bool(shared),"map shared pixels");
        D3D12_COMMAND_QUEUE_DESC desc{};
        desc.Type=D3D12_COMMAND_LIST_TYPE_DIRECT;
        check(device->CreateCommandQueue(&desc,IID_PPV_ARGS(&queue)),"queue");
        check(device->CreateCommandAllocator(desc.Type,IID_PPV_ARGS(&allocator)),"allocator");
        check(device->CreateCommandList(0,desc.Type,allocator.Get(),nullptr,IID_PPV_ARGS(&list)),"list");
        check(list->Close(),"initial close");
        check(device->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)),"fence");
        event.reset(CreateEventW(nullptr,FALSE,FALSE,nullptr));
        require(bool(event),"fence event");
        setup(inputs[0],w,h,DXGI_FORMAT_R16G16B16A16_FLOAT,8,0);
        setup(inputs[1],w,h,DXGI_FORMAT_R32_FLOAT,4,in*8);
        setup(inputs[2],w,h,DXGI_FORMAT_R16G16_FLOAT,4,in*12);
        setup(output,W,H,DXGI_FORMAT_R16G16B16A16_FLOAT,8,in*16,true);
        ffxQueryDescUpscaleGetJitterPhaseCount q{{FFX_API_QUERY_DESC_TYPE_UPSCALE_GETJITTERPHASECOUNT},w,W,&phases};
        check(api.Query(&context,&q.header),"jitter count");
        require(phases>0 && phases<=1024,"invalid phase count");
        FfxApiEffectMemoryUsage usage{};
        ffxQueryDescUpscaleGetGPUMemoryUsage mem{{FFX_API_QUERY_DESC_TYPE_UPSCALE_GPU_MEMORY_USAGE},&usage};
        if(api.Query(&context,&mem.header)!=0) usage={};
        cout<<"READY\t"<<phases<<"\t"<<usage.totalUsageInBytes<<endl;
    }
    void transition(Plane& p,D3D12_RESOURCE_STATES before,D3D12_RESOURCE_STATES after) {
        D3D12_RESOURCE_BARRIER b{};
        b.Type=D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b.Transition={p.tex.Get(),D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES,before,after};
        list->ResourceBarrier(1,&b);
    }
    void transfer(Plane& p,bool readback) {
        void* addr=nullptr;
        D3D12_RANGE range{0,readback?SIZE_T(p.size):0};
        check(p.buffer->Map(0,&range,&addr),"map");
        for(unsigned y=0;y<p.height;++y) {
            BYTE* cpu=static_cast<BYTE*>(shared.get())+p.offset+y*p.row;
            BYTE* staging=static_cast<BYTE*>(addr)+p.layout.Offset+size_t(y)*p.layout.Footprint.RowPitch;
            if(readback) memcpy(cpu,staging,p.row); else memcpy(staging,cpu,p.row);
        }
        D3D12_RANGE noWrite{0,0};
        p.buffer->Unmap(0,readback?&noWrite:nullptr);
    }
    void copy(Plane& p,bool toBuffer) {
        D3D12_TEXTURE_COPY_LOCATION tex{},buf{};
        tex.pResource=p.tex.Get();tex.Type=D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        buf.pResource=p.buffer.Get();buf.Type=D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        buf.PlacedFootprint=p.layout;
        list->CopyTextureRegion(toBuffer?&buf:&tex,0,0,0,toBuffer?&tex:&buf,nullptr);
    }
    void dispatch(istringstream& stream) {
        ffxDispatchDescUpscale d{};
        int reset=0;
        require(bool(stream>>reset>>d.jitterOffset.x>>d.jitterOffset.y>>d.cameraNear>>d.cameraFar
                           >>d.cameraFovAngleVertical>>d.frameTimeDelta>>d.sharpness>>d.viewSpaceToMetersFactor),"frame parameters");
        require(d.cameraNear>0 && d.cameraFar>d.cameraNear && d.cameraFovAngleVertical>0 &&
                d.cameraFovAngleVertical<3.142f && d.frameTimeDelta>0 && d.sharpness>=0 && d.sharpness<=1 &&
                d.viewSpaceToMetersFactor>0 && abs(d.jitterOffset.x)<1 && abs(d.jitterOffset.y)<1,"frame parameter range");
        // The previous submission has already completed on the fence. A
        // fresh context resets provider-private history, including exposure.
        if(serial && reset) {
            check(api.DestroyContext(&context,nullptr),"release previous shot");
            context=nullptr;
            bind(providerId);
        }
        check(allocator->Reset(),"allocator reset");
        check(list->Reset(allocator.Get(),nullptr),"list reset");
        for(auto& p:inputs) {
            transfer(p,false);
            copy(p,false);
            transition(p,D3D12_RESOURCE_STATE_COPY_DEST,D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);
        }
        d.header.type=FFX_API_DISPATCH_DESC_TYPE_UPSCALE;
        d.commandList=list.Get();
        d.color=ffxApiGetResourceDX12(inputs[0].tex.Get());
        d.depth=ffxApiGetResourceDX12(inputs[1].tex.Get());
        d.motionVectors=ffxApiGetResourceDX12(inputs[2].tex.Get());
        d.output=ffxApiGetResourceDX12(output.tex.Get(),FFX_API_RESOURCE_STATE_UNORDERED_ACCESS);
        d.motionVectorScale={1,1};d.renderSize={w,h};d.upscaleSize={W,H};
        d.preExposure=1;d.reset=reset!=0 || !serial;d.enableSharpening=d.sharpness>0;
        check(api.Dispatch(&context,&d.header),"dispatch");
        for(auto& p:inputs) transition(p,D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE,D3D12_RESOURCE_STATE_COPY_DEST);
        transition(output,D3D12_RESOURCE_STATE_UNORDERED_ACCESS,D3D12_RESOURCE_STATE_COPY_SOURCE);
        copy(output,true);
        transition(output,D3D12_RESOURCE_STATE_COPY_SOURCE,D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
        check(list->Close(),"list close");
        ID3D12CommandList* submit[]={list.Get()};
        queue->ExecuteCommandLists(1,submit);
        check(queue->Signal(fence.Get(),++serial),"signal");
        check(fence->SetEventOnCompletion(serial,event.get()),"fence setup");
        require(WaitForSingleObject(event.get(),60000)==WAIT_OBJECT_0,"GPU timeout");
        check(device->GetDeviceRemovedReason(),"GPU removed");
        transfer(output,true);
        cout<<"DONE\t"<<serial<<endl;
    }
    void run() {
        string line;
        while(getline(cin,line)) {
            istringstream s(line);
            char cmd=0; s>>cmd;
            if(cmd=='X') break;
            if(cmd=='M') memory();
            else if(cmd=='F') dispatch(s);
            else if(cmd=='J') {
                int frame;
                require(bool(s>>frame) && frame>=0,"jitter index");
                jitter(frame);
            } else throw runtime_error("unknown request");
        }
    }
};

int main(int argc,char** argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS|SEM_NOGPFAULTERRORBOX);
    try {
        require(argc==2 || argc==8,"expected mode [width height outputWidth outputHeight mapping parent]");
        unsigned w=640,h=360,W=960,H=540;
        if(argc==8) {
            w=stoul(argv[2]);h=stoul(argv[3]);W=stoul(argv[4]);H=stoul(argv[5]);
            // The UI can terminate Blender while the driver is compiling or
            // waiting on a fence. A waitable parent handle also covers that case.
            HANDLE parent=OpenProcess(SYNCHRONIZE,FALSE,stoul(argv[7]));
            require(parent!=nullptr,"parent handle");
            thread([parent]{
                if(WaitForSingleObject(parent,INFINITE)==WAIT_OBJECT_0)
                    TerminateProcess(GetCurrentProcess(),3);
            }).detach();
        }
        require(w>=4 && h>=4 && W>=w && H>=h && W<=8192 && H<=8192,"image dimensions");
        Runtime app(w,h,W,H);
        app.start(argc>1?argv[1]:"AUTO");
        if(argc==8) {app.prepare(argv[6]);app.run();}
        return 0;
    } catch(const exception& e) { cout<<"ERROR\t"<<e.what()<<endl; return 1; }
}

// SPDX-License-Identifier: GPL-3.0-or-later
#define NOMINMAX
#include <algorithm>
#include <d3d11.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <cstdio>
#include <wincodec.h>
#include <vector>
#include "easu.h"
#include "rcas.h"
#include "png.h"
using Microsoft::WRL::ComPtr;
#define CHK(op) {HRESULT hr=(op);if(FAILED(hr)){printf("failed %d: %08x\n",__LINE__,hr);return __LINE__;}}
ComPtr<ID3D11Device> d;
ComPtr<ID3D11DeviceContext> c;
ComPtr<ID3D11ComputeShader> e,r;
ComPtr<ID3D11SamplerState> samp;
#define API extern "C" __declspec(dllexport) int

// The module lives only in the separate Blender render process.
ComPtr<ID3D11Buffer> config;
API init(wchar_t *name){
 const D3D_FEATURE_LEVEL level=D3D_FEATURE_LEVEL_11_0;
 // Explicit, process-local QA switch. Never silently substitute software.
 wchar_t software[2]={};
 if(GetEnvironmentVariableW(L"RRA_TEST_WARP",software,2)==1 && software[0]==L'1'){
  CHK(D3D11CreateDevice(nullptr,D3D_DRIVER_TYPE_WARP,nullptr,0,&level,1,D3D11_SDK_VERSION,&d,nullptr,&c))
  wcscpy_s(name,128,L"Microsoft WARP (software)");
 }else{
 ComPtr<IDXGIFactory1> factory;
 CHK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)))
 ComPtr<IDXGIAdapter1> pick;
 SIZE_T best=0;
 for(UINT i=0;;++i){
  ComPtr<IDXGIAdapter1> adapter;
  auto enumResult=factory->EnumAdapters1(i,&adapter);
  if(enumResult==DXGI_ERROR_NOT_FOUND) break;
  CHK(enumResult)
  DXGI_ADAPTER_DESC1 info;
  CHK(adapter->GetDesc1(&info))
  if(info.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) continue;
  SIZE_T score=info.DedicatedVideoMemory+(info.VendorId==0x1002?(1ull<<50):0);
  if(!pick || score>best){pick=adapter;best=score;wcscpy_s(name,128,info.Description);}
 }
 if(!pick) return -1;
 CHK(D3D11CreateDevice(pick.Get(),D3D_DRIVER_TYPE_UNKNOWN,nullptr,0,&level,1,D3D11_SDK_VERSION,&d,nullptr,&c))
 }
 D3D11_BUFFER_DESC bd={};bd.ByteWidth=16;bd.BindFlags=D3D11_BIND_CONSTANT_BUFFER;
 CHK(d->CreateBuffer(&bd,nullptr,&config))
 CHK(d->CreateComputeShader(easu,sizeof(easu),nullptr,&e))
 CHK(d->CreateComputeShader(rcas,sizeof(rcas),nullptr,&r))
 D3D11_SAMPLER_DESC sd={};sd.AddressU=sd.AddressV=sd.AddressW=D3D11_TEXTURE_ADDRESS_CLAMP;
 sd.Filter=D3D11_FILTER_MIN_MAG_MIP_LINEAR;sd.ComparisonFunc=D3D11_COMPARISON_NEVER;sd.MaxLOD=D3D11_FLOAT32_MAX;
 CHK(d->CreateSamplerState(&sd,&samp))
 return 0;
}

// Report the OS budget for THIS renderer and the adapter actually selected.
// Do not change system reservations, driver state or device preferences.
API memory_budget(UINT64* budget, UINT64* used, UINT64* ram){
 if(!budget || !used || !ram) return -2;
 *budget=*used=*ram=0;
 MEMORYSTATUSEX mem={};mem.dwLength=sizeof(mem);
 if(GlobalMemoryStatusEx(&mem)) *ram=mem.ullAvailPhys;
 ComPtr<IDXGIDevice> dev;
 ComPtr<IDXGIAdapter> adapter;
 ComPtr<IDXGIAdapter3> monitor;
 DXGI_QUERY_VIDEO_MEMORY_INFO info={};
 if(!d || FAILED(d.As(&dev)) || FAILED(dev->GetAdapter(&adapter)) ||
    FAILED(adapter.As(&monitor)) ||
    FAILED(monitor->QueryVideoMemoryInfo(0,DXGI_MEMORY_SEGMENT_GROUP_LOCAL,&info)) ||
    !info.Budget) return 1;
 *budget=info.Budget; *used=info.CurrentUsage;
 return 0;
}

// Decode the display-referred PNG without a second color transform.
struct ComScope {
 HRESULT result=CoInitializeEx(nullptr,COINIT_MULTITHREADED);
 ~ComScope(){if(SUCCEEDED(result))CoUninitialize();}
};
API decode(const wchar_t* path,unsigned w,unsigned h,BYTE* in){
 if(!path || !in || !w || !h || w>8192 || h>8192) return -2;
 ComScope scope;
 if(scope.result!=RPC_E_CHANGED_MODE) {CHK(scope.result)}
 ComPtr<IWICImagingFactory> factory;
 CHK(CoCreateInstance(CLSID_WICImagingFactory,nullptr,CLSCTX_INPROC_SERVER,IID_PPV_ARGS(&factory)))
 ComPtr<IWICBitmapDecoder> decoder;
 CHK(factory->CreateDecoderFromFilename(path,nullptr,GENERIC_READ,WICDecodeMetadataCacheOnLoad,&decoder))
 ComPtr<IWICBitmapFrameDecode> frame;
 CHK(decoder->GetFrame(0,&frame))
 UINT iw,ih;CHK(frame->GetSize(&iw,&ih))
 if(w!=iw || h!=ih) return -3;
 ComPtr<IWICFormatConverter> converter;
 CHK(factory->CreateFormatConverter(&converter))
 CHK(converter->Initialize(frame.Get(),GUID_WICPixelFormat32bppRGBA,WICBitmapDitherTypeNone,nullptr,0,WICBitmapPaletteTypeCustom))

 CHK(converter->CopyPixels(nullptr,w*4,UINT(w*h*4),in))
 return 0;
}

// One set per private worker. Never retain old sizes across a probe switch.
struct Surfaces {
 ComPtr<ID3D11Texture2D> a,b,f,stage;
 ComPtr<ID3D11ShaderResourceView> srv[2];
 ComPtr<ID3D11UnorderedAccessView> uav[2];
 unsigned iw=0,ih=0,ow=0,oh=0;
 bool linear=false,bgra=false;
 bool matches(unsigned w,unsigned h,unsigned W,unsigned H,bool hdr,bool mapped) const {
  return stage && iw==w && ih==h && ow==W && oh==H && hdr==linear && bgra==mapped;
 }
 int allocate(const void* in,unsigned w,unsigned h,unsigned W,unsigned H,bool hdr,
              DXGI_FORMAT format,UINT bpp,bool mapped){
  D3D11_TEXTURE2D_DESC t={};t.Width=w;t.Height=h;t.MipLevels=t.ArraySize=t.SampleDesc.Count=1;t.Format=format;t.BindFlags=D3D11_BIND_SHADER_RESOURCE;
  D3D11_SUBRESOURCE_DATA raw={in,w*bpp,0};
  if(mapped){
   t.Format=DXGI_FORMAT_B8G8R8A8_UNORM;
   t.Usage=D3D11_USAGE_DYNAMIC;t.CPUAccessFlags=D3D11_CPU_ACCESS_WRITE;
  }
  CHK(d->CreateTexture2D(&t,mapped?nullptr:&raw,&a))
  t.Usage=D3D11_USAGE_DEFAULT;t.CPUAccessFlags=0;
  t.Width=W;t.Height=H;t.Format=hdr?format:DXGI_FORMAT_R16G16B16A16_FLOAT;t.BindFlags|=D3D11_BIND_UNORDERED_ACCESS;
  CHK(d->CreateTexture2D(&t,nullptr,&b))
  t.Format=format;t.BindFlags=D3D11_BIND_UNORDERED_ACCESS;
  CHK(d->CreateTexture2D(&t,nullptr,&f))
  t.Usage=D3D11_USAGE_STAGING;t.BindFlags=0;t.CPUAccessFlags=D3D11_CPU_ACCESS_READ;
  CHK(d->CreateTexture2D(&t,nullptr,&stage))
  for(int i=0;i<2;i++){
   CHK(d->CreateShaderResourceView(i?b.Get():a.Get(),nullptr,&srv[i]))
   CHK(d->CreateUnorderedAccessView(i?f.Get():b.Get(),nullptr,&uav[i]))
  }
  iw=w; ih=h; ow=W; oh=H; linear=hdr; bgra=mapped;
  return 0;
 }
};
static Surfaces cached;
static bool retainTextures=false;
static int cacheHits=0;
API texture_cache(int enable){
 cached=Surfaces{};
 retainTextures=enable!=0;
 cacheHits=0;
 return 0;
}
API texture_hits(){return cacheHits;}
API evict_textures(){
 cached=Surfaces{};
 retainTextures=false;
 if(c) c->Flush();
 return 0;
}

// HDR surfaces remain floating point throughout both passes.
static int dispatch(const void* in,unsigned w,unsigned h,BYTE* out,unsigned W,unsigned H,float sharp,int protect,bool hdr,bool rgba=false,int origin=0){
 const UINT bpp=hdr?16:4;
 const auto format=hdr?DXGI_FORMAT_R32G32B32A32_FLOAT:DXGI_FORMAT_R8G8B8A8_UNORM;
 float cb[4]={sharp,float(protect),hdr?1.f:0.f,rgba?1.f:0.f};
 c->UpdateSubresource(config.Get(),0,nullptr,cb,0,0);

 Surfaces local;
 auto& tex=retainTextures?cached:local;
 if(!tex.matches(w,h,W,H,hdr,origin!=0)){
  tex=Surfaces{};
  int err=tex.allocate(in,w,h,W,H,hdr,format,bpp,origin!=0);
  if(err){tex=Surfaces{};return err;}
 }else{
  if(!origin) c->UpdateSubresource(tex.a.Get(),0,nullptr,in,w*bpp,0);
  ++cacheHits;
 }
 if(origin){
  D3D11_MAPPED_SUBRESOURCE upload={};
  CHK(c->Map(tex.a.Get(),0,D3D11_MAP_WRITE_DISCARD,0,&upload))
  for(unsigned y=0;y<h;y++){
   unsigned row=origin>0?y:h-1-y;
   memcpy(static_cast<BYTE*>(upload.pData)+size_t(y)*upload.RowPitch,
          static_cast<const BYTE*>(in)+size_t(row)*w*4,w*4);
  }
  c->Unmap(tex.a.Get(),0);
 }
 auto& f=tex.f; auto& stage=tex.stage;
 for(int i=0;i<2;i++){
  auto& srv=tex.srv[i];auto& uav=tex.uav[i];
  c->CSSetConstantBuffers(0,1,config.GetAddressOf());
  c->CSSetShader(i?r.Get():e.Get(),nullptr,0);c->CSSetSamplers(0,1,samp.GetAddressOf());
  c->CSSetShaderResources(0,1,srv.GetAddressOf());c->CSSetUnorderedAccessViews(0,1,uav.GetAddressOf(),nullptr);
  c->Dispatch((W+7)/8,(H+7)/8,1);c->ClearState();
 }
 c->CopyResource(stage.Get(),f.Get());D3D11_MAPPED_SUBRESOURCE m;
 CHK(c->Map(stage.Get(),0,D3D11_MAP_READ,0,&m))
 for(unsigned y=0;y<H;y++)memcpy(out+y*W*bpp,((unsigned char*)m.pData)+size_t(y)*m.RowPitch,W*bpp);
 c->Unmap(stage.Get(),0);
 return 0;
}

// A read-only mapping stays alive until dispatch returns. No decoded heap
// image, in-place row reversal, or CPU red/blue swizzle is required.
API upscale_mapped(const BYTE* data,size_t length,unsigned w,unsigned h,BYTE* out,
                   unsigned W,unsigned H,float sharp,int protect){
 if(!config || !data || !out || !w || !h || W<w || H<h || W>8192 || H>8192) return -2;
 if(length<18 || data[0] || data[1] || data[2]!=2 || data[16]!=32 ||
    (data[17]&0xdf)!=8) return -6;
 if(data[12]+256u*data[13]!=w || data[14]+256u*data[15]!=h) return -3;
 const size_t bytes=size_t(w)*h*4;
 if(length-18<bytes) return -6;
 const BYTE* pixels=data+18;
 for(size_t k=3;k<bytes;k+=4) if(pixels[k]!=255) return -5;
 try{return dispatch(pixels,w,h,out,W,H,sharp,protect,false,false,(data[17]&32)?1:-1);}
 catch(...){return -4;}
}

// Staging validates TIFF strips and passes only the mapped RGBA raster.
// With origin=0 dispatch uses the original RGBA layout and UpdateSubresource.
API upscale_packed(const BYTE* pixels,size_t length,unsigned w,unsigned h,BYTE* out,
                   unsigned W,unsigned H,float sharp,int protect){
 if(!config || !pixels || !out || !w || !h || W<w || H<h || W>8192 || H>8192) return -2;
 if(length!=size_t(w)*h*4) return -6;
 for(size_t k=3;k<length;k+=4) if(pixels[k]!=255) return -5;
 try{return dispatch(pixels,w,h,out,W,H,sharp,protect,false);}
 catch(...){return -4;}
}

// Blender TARGA_RAW, 8-bit BGRA. Only used for private intermediate files.
// Reject other layouts rather than silently changing color, origin or alpha.
API decode_tga(const wchar_t* path,unsigned w,unsigned h,BYTE* dst){
 if(!path || !dst || !w || !h || w>8192 || h>8192) return -2;
 FILE *fp=nullptr;
 if(_wfopen_s(&fp,path,L"rb") || !fp) return -6;
 BYTE header[18]={};
 if(fread(header,1,18,fp)!=18 || header[0] || header[1] || header[2]!=2 ||
    header[16]!=32 || (header[17]&0xdf)!=8){
  fclose(fp); return -6;
 }
 if((header[12]+256u*header[13])!=w || (header[14]+256u*header[15])!=h){
  fclose(fp); return -3;
 }
 const unsigned stride=4*w;
 if(fread(dst,stride,h,fp)!=h){fclose(fp); return -6;}
 fclose(fp);
 if(!(header[17]&32)){
  for(unsigned y=0;y<h/2;++y)
   std::swap_ranges(dst+y*stride,dst+(y+1)*stride,dst+(h-1-y)*stride);
 }
 for(unsigned y=0;y<h;++y){
  BYTE* row=dst+y*stride;
  for(unsigned x=0;x<stride;x+=4) std::swap(row[x],row[x+2]);
 }
 return 0;
}

// Convert RGBA to PNG Sub-filtered RGB without strided NumPy copies.
API sub_rgb(const BYTE* src,unsigned w,unsigned rows,BYTE* dst){
 if(!src || !dst || !w || w>8192 || !rows || rows>8192) return -2;
 for(unsigned y=0;y<rows;++y){
  *dst++=1;
  BYTE r=0,g=0,b=0;
  for(unsigned x=0;x<w;++x,src+=4){
   *dst++=BYTE(src[0]-r); *dst++=BYTE(src[1]-g); *dst++=BYTE(src[2]-b);
   r=src[0]; g=src[1]; b=src[2];
  }
 }
 return 0;
}

static int process(const wchar_t* path,unsigned w,unsigned h,unsigned char* out,unsigned W,unsigned H,float sharp,int protect){
 if(!config || !path || !out || w<1 || h<1 || W<w || H<h || W>8192 || H>8192) return -2;
 std::vector<BYTE> pixels(w*h*4);
 BYTE *in=pixels.data();
 const wchar_t* ext=wcsrchr(path,L'.');
 int err=(ext && !_wcsicmp(ext,L".tga"))?decode_tga(path,w,h,in):decode(path,w,h,in);
 if(err) return err;
 for(size_t k=3;k<pixels.size();k+=4) if(in[k]!=255) return -5;
 return dispatch(in,w,h,out,W,H,sharp,protect,false);
}

API upscale_linear(const float* pixels,unsigned w,unsigned h,float* out,unsigned W,unsigned H,float sharp,int protect){
 if(!config || !pixels || !out || w<1 || h<1 || W<w || H<h || W>8192 || H>8192) return -2;
 try {return dispatch(pixels,w,h,reinterpret_cast<BYTE*>(out),W,H,sharp,protect,true);}
 catch(...) {return -4;}
}

API upscale_rgba(const float* pixels,unsigned w,unsigned h,float* out,unsigned W,unsigned H,float sharp,int protect){
 if(!config || !pixels || !out || w<1 || h<1 || W<w || H<h || W>8192 || H>8192) return -2;
 try {return dispatch(pixels,w,h,reinterpret_cast<BYTE*>(out),W,H,sharp,protect,true,true);}
 catch(...) {return -4;}
}

API upscale(const wchar_t* path,unsigned w,unsigned h,unsigned char* out,unsigned W,unsigned H,float sharp,int protect){
 try {return process(path,w,h,out,W,H,sharp,protect);} catch(...) {return -4;}
}

API release_gpu(){
 texture_cache(0);
 if(c){c->ClearState();c->Flush();}
 config.Reset(); samp.Reset(); r.Reset(); e.Reset(); c.Reset(); d.Reset();
 return 0;
}

// Screen-space stabilization for small residuals only. No extrapolation or motion vectors.
// Source and history are separate buffers; never read an already filtered neighbor.
static inline int delta(const BYTE* a,const BYTE* b){
 return std::max(abs(a[0]-b[0]),std::max(abs(a[1]-b[1]),abs(a[2]-b[2])));
}
API stabilize(const BYTE *now,const BYTE *old,BYTE *out,int w,int h,float strength){
 if(!now || !old || !out || w<3 || h<3 || w>8192 || h>8192) return -1;
 const int stride=4*w;
 memcpy(out,now,size_t(h)*stride);
 int changed=0;
 for(int y=1;y<h-1;y++){
  for(int x=1;x<w-1;x++){
   int i=y*stride+x*4;
   auto a=now+i,b=old+i;
   if(a[3]!=255 || b[3]!=255) continue;
   int diff=delta(a,b);
   if(!diff || diff>=22) continue;
   int edge=0, motion=diff;
   for(int step:{-4,4,-stride,stride}){
    edge=std::max(edge,delta(a,a+step));
    motion=std::max(motion,delta(a+step,b+step));
    if(a[step+3]!=255 || b[step+3]!=255) motion=255;
   }
   if(edge>=48 || motion>=30) continue;
   float weight=strength*std::min(1.f,(22-diff)/10.f)
                         *std::min(1.f,(30-motion)/14.f)
                         *std::min(1.f,(48-edge)/31.f);
   for(int k=0;k<3;k++){
    int d=std::clamp(int((int(b[k])-a[k])*weight+((b[k]>a[k])?.5f:-.5f)),-5,5);
    out[i+k]=BYTE(int(a[k])+d);
   }
   if(delta(a,out+i)) changed++;
  }
 }
 return changed;
}

#include <cmath>
// Per-pixel motion in PNG coordinates, view distance and layer id.
// stats = alpha/border, depth, lighting, line, accepted, changed, specular.
API reproject(const BYTE* now,const BYTE* old,const float* motion,const float* prev,
              BYTE* out,int w,int h,float strength,unsigned* stats){
 if(!now || !old || !motion || !prev || !out || !stats ||
    w<4 || h<4 || w>8192 || h>8192 || !(strength>=0 && strength<=.75f)) return -1;
 const int stride=4*w;
 memcpy(out,now,size_t(h)*stride);
 std::fill(stats,stats+7,0u);
 for(int y=1;y<h-1;++y) for(int x=1;x<w-1;++x){
  const int i=4*(y*w+x);
  auto a=now+i;
  auto v=motion+i;
  float px=x+v[0],py=y+v[1],z=v[2];
  if(a[3]!=255 || v[3]<.5f || !(z>0 && z<1.e9f) ||
     !(px>=0 && py>=0 && px<w-1 && py<h-1)){
   ++stats[0]; continue;
  }
  int u=int(px),k=int(py);
  float dx=px-u,dy=py-k;
  int off=4*(u+w*k);
  const float tol=std::max(.001f,.025f*z);
  float past[3]={};
  bool reject=false;
  for(int j=0;j<4;++j){
   float weight=((j&1)?dx:1-dx)*((j&2)?dy:1-dy);
   if(weight==0) continue;
   int q=off+(j&1)*4+(j>>1)*stride;
   if(prev[q+3]!=v[3] || old[q+3]!=255 || !(std::abs(prev[q+2]-z)<=tol)){
    reject=true; break;
   }
   for(int c=0;c<3;++c) past[c]+=weight*old[q+c];
  }
  if(reject){++stats[1];continue;}
  int low[3]={a[0],a[1],a[2]},high[3]={a[0],a[1],a[2]};
  int edge=0;
  for(int t:{-4,4,-stride,stride}){
   if(a[t+3]!=255 || v[t+3]!=v[3] || !(std::abs(v[t+2]-z)<=2*tol) ||
      std::abs(v[t]-v[0])>1.5f || std::abs(v[t+1]-v[1])>1.5f){
    reject=true;break;
   }
   edge=std::max(edge,delta(a,a+t));
   for(int c=0;c<3;++c){
    low[c]=std::min(low[c],int(a[t+c]));
    high[c]=std::max(high[c],int(a[t+c]));
   }
  }
  if(reject || edge>=54){++stats[3];continue;}
  float diff=0;
  for(int c=0;c<3;++c) diff=std::max(diff,std::abs(past[c]-a[c]));
  bool bright=std::max({a[0],a[1],a[2]})>=225;
  float cutoff=bright?12.f:29.f;
  if(diff>=cutoff){++stats[2];continue;}
  if(bright) ++stats[6];
  float blend=strength*std::min(1.f,(cutoff-diff)/(.55f*cutoff))
                      *std::min(1.f,(54-edge)/34.f);
  // Tighten history bounds near moving contours and bright highlights.
  int margin=bright?2:5;
  int limit=bright?2:6;
  for(int c=0;c<3;++c){
   float value=std::clamp(past[c],float(low[c]-margin),float(high[c]+margin));
   int step=std::clamp(int(std::round((value-a[c])*blend)),-limit,limit);
   out[i+c]=BYTE(std::clamp(a[c]+step,0,255));
  }
  ++stats[4];
  if(delta(a,out+i)) ++stats[5];
 }
 return 0;
}

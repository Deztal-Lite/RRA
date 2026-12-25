// SPDX-License-Identifier: GPL-3.0-or-later
#include <d3d11.h>
#include <wrl/client.h>
#include <cstdio>
#include <wincodec.h>
#include <vector>
#include "easu.h"
#include "rcas.h"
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
 const D3D_FEATURE_LEVEL level=D3D_FEATURE_LEVEL_11_0;
 CHK(D3D11CreateDevice(pick.Get(),D3D_DRIVER_TYPE_UNKNOWN,nullptr,0,&level,1,D3D11_SDK_VERSION,&d,nullptr,&c))
 D3D11_BUFFER_DESC bd={};bd.ByteWidth=16;bd.BindFlags=D3D11_BIND_CONSTANT_BUFFER;
 CHK(d->CreateBuffer(&bd,nullptr,&config))
 CHK(d->CreateComputeShader(easu,sizeof(easu),nullptr,&e))
 CHK(d->CreateComputeShader(rcas,sizeof(rcas),nullptr,&r))
 D3D11_SAMPLER_DESC sd={};sd.AddressU=sd.AddressV=sd.AddressW=D3D11_TEXTURE_ADDRESS_CLAMP;
 sd.Filter=D3D11_FILTER_MIN_MAG_MIP_LINEAR;sd.ComparisonFunc=D3D11_COMPARISON_NEVER;sd.MaxLOD=D3D11_FLOAT32_MAX;
 CHK(d->CreateSamplerState(&sd,&samp))
 return 0;
}

// Decode the display-referred PNG without a second color transform.
struct ComScope {
 HRESULT result=CoInitializeEx(nullptr,COINIT_MULTITHREADED);
 ~ComScope(){if(SUCCEEDED(result))CoUninitialize();}
};
static int process(const wchar_t* path,unsigned w,unsigned h,unsigned char* out,unsigned W,unsigned H,float sharp){
 if(!config || !path || !out || w<1 || h<1 || W<w || H<h || W>8192 || H>8192) return -2;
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
 std::vector<BYTE> pixels(w*h*4);
 BYTE *in=pixels.data();
 CHK(converter->CopyPixels(nullptr,w*4,UINT(pixels.size()),in))
 for(size_t k=3;k<pixels.size();k+=4) if(in[k]!=255) return -5;
 float cb[4]={sharp,0,0,0};
 c->UpdateSubresource(config.Get(),0,nullptr,cb,0,0);

 D3D11_TEXTURE2D_DESC t={};t.Width=w;t.Height=h;t.MipLevels=t.ArraySize=t.SampleDesc.Count=1;t.Format=DXGI_FORMAT_R8G8B8A8_UNORM;t.BindFlags=D3D11_BIND_SHADER_RESOURCE;
 D3D11_SUBRESOURCE_DATA raw={in,w*4,0};
 ComPtr<ID3D11Texture2D> a,b,f,stage;
 CHK(d->CreateTexture2D(&t,&raw,&a))
 t.Width=W;t.Height=H;t.Format=DXGI_FORMAT_R16G16B16A16_FLOAT;t.BindFlags|=D3D11_BIND_UNORDERED_ACCESS;
 CHK(d->CreateTexture2D(&t,nullptr,&b))
 t.Format=DXGI_FORMAT_R8G8B8A8_UNORM;t.BindFlags=D3D11_BIND_UNORDERED_ACCESS;
 CHK(d->CreateTexture2D(&t,nullptr,&f))
 t.Usage=D3D11_USAGE_STAGING;t.BindFlags=0;t.CPUAccessFlags=D3D11_CPU_ACCESS_READ;
 CHK(d->CreateTexture2D(&t,nullptr,&stage))
 for(int i=0;i<2;i++){
  ComPtr<ID3D11ShaderResourceView> srv;
  ComPtr<ID3D11UnorderedAccessView> uav;
  CHK(d->CreateShaderResourceView(i?b.Get():a.Get(),nullptr,&srv))
  CHK(d->CreateUnorderedAccessView(i?f.Get():b.Get(),nullptr,&uav))
  c->CSSetConstantBuffers(0,1,config.GetAddressOf());
  c->CSSetShader(i?r.Get():e.Get(),nullptr,0);c->CSSetSamplers(0,1,samp.GetAddressOf());
  c->CSSetShaderResources(0,1,srv.GetAddressOf());c->CSSetUnorderedAccessViews(0,1,uav.GetAddressOf(),nullptr);
  c->Dispatch((W+7)/8,(H+7)/8,1);c->ClearState();
 }
 c->CopyResource(stage.Get(),f.Get());D3D11_MAPPED_SUBRESOURCE m;
 CHK(c->Map(stage.Get(),0,D3D11_MAP_READ,0,&m))
 for(unsigned y=0;y<H;y++)memcpy(out+y*W*4,((unsigned char*)m.pData)+y*m.RowPitch,W*4);
 c->Unmap(stage.Get(),0);
 return 0;
}

API upscale(const wchar_t* path,unsigned w,unsigned h,unsigned char* out,unsigned W,unsigned H,float sharp){
 try {return process(path,w,h,out,W,H,sharp);} catch(...) {return -4;}
}

API release_gpu(){
 if(c){c->ClearState();c->Flush();}
 config.Reset(); samp.Reset(); r.Reset(); e.Reset(); c.Reset(); d.Reset();
 return 0;
}

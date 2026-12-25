#define A_GPU 1
#define A_HLSL 1
#define FSR_EASU_F 1
#define FSR_RCAS_F 1
#include "ffx_a.h"
#include "ffx_fsr1.h"
cbuffer Config : register(b0) { float sharpness; float3 pad; };
Texture2D<float4> src:register(t0);
RWTexture2D<float4> dst:register(u0);
SamplerState samp:register(s0);
float4 FsrEasuRF(float2 p){return src.GatherRed(samp,p);}
float4 FsrEasuGF(float2 p){return src.GatherGreen(samp,p);}
float4 FsrEasuBF(float2 p){return src.GatherBlue(samp,p);}
float4 FsrRcasLoadF(int2 p){uint w,h;src.GetDimensions(w,h);return src.Load(int3(clamp(p,int2(0,0),int2(w,h)-1),0));}
void FsrRcasInputF(inout float r,inout float g,inout float b){}
[numthreads(8,8,1)]
void easu(uint3 pos:SV_DispatchThreadID){
uint w,h,x,y;src.GetDimensions(w,h);dst.GetDimensions(x,y);
if(pos.x>=x||pos.y>=y) return;
uint4 a,b,c,d;FsrEasuCon(a,b,c,d,w,h,w,h,x,y);
float3 v;FsrEasuF(v,pos.xy,a,b,c,d);dst[pos.xy]=float4(v,1);
}
[numthreads(8,8,1)]
void rcas(uint3 pos:SV_DispatchThreadID){
uint w,h;dst.GetDimensions(w,h);if(pos.x>=w||pos.y>=h) return;
uint4 a;FsrRcasCon(a,0.0);
float r,g,b;FsrRcasF(r,g,b,pos.xy,a);dst[pos.xy]=float4(lerp(src.Load(int3(pos.xy,0)).rgb,float3(r,g,b),sharpness),1);
}

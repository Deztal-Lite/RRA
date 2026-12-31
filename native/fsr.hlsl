#define A_GPU 1
#define A_HLSL 1
#define FSR_EASU_F 1
#define FSR_RCAS_F 1
#include "ffx_a.h"
#include "ffx_fsr1.h"
cbuffer Config : register(b0) { float sharpness; float protect; float hdr; float rgba; };
Texture2D<float4> src:register(t0);
RWTexture2D<float4> dst:register(u0);
SamplerState samp:register(s0);
// Compress positive scene-linear radiance only within FSR. Undo before compositing.
float4 perceptual(float4 c){
 if(hdr<0.5) return c;
 c=clamp(c,0,65504);
 return sqrt(c/(1+c));
}
float4 FsrEasuRF(float2 p){return perceptual(src.GatherRed(samp,p));}
float4 FsrEasuGF(float2 p){return perceptual(src.GatherGreen(samp,p));}
float4 FsrEasuBF(float2 p){return perceptual(src.GatherBlue(samp,p));}
float4 FsrRcasLoadF(int2 p){uint w,h;src.GetDimensions(w,h);return src.Load(int3(clamp(p,int2(0,0),int2(w,h)-1),0));}
void FsrRcasInputF(inout float r,inout float g,inout float b){}
[numthreads(8,8,1)]
void easu(uint3 pos:SV_DispatchThreadID){
uint w,h,x,y;src.GetDimensions(w,h);dst.GetDimensions(x,y);
if(pos.x>=x||pos.y>=y) return;
uint4 a,b,c,d;FsrEasuCon(a,b,c,d,w,h,w,h,x,y);
float3 v;FsrEasuF(v,pos.xy,a,b,c,d);
float coverage=1;
if(rgba>0){
 // At silhouettes interpolate coverage and premultiplied RGB with the same kernel.
 float2 uv=(float2(pos.xy)+.5)/float2(x,y);
 float4 sampleColor=src.SampleLevel(samp,uv,0);
 coverage=saturate(sampleColor.a);
 float4 neighbors=src.GatherAlpha(samp,uv);
 if(min(min(neighbors.x,neighbors.y),min(neighbors.z,neighbors.w))<.999)
    v=perceptual(sampleColor).rgb;
}
dst[pos.xy]=float4(v,coverage);
}
[numthreads(8,8,1)]
void rcas(uint3 pos:SV_DispatchThreadID){
uint w,h;dst.GetDimensions(w,h);if(pos.x>=w||pos.y>=h) return;
uint4 a;FsrRcasCon(a,0.0);
float r,g,b;FsrRcasF(r,g,b,pos.xy,a);
int2 p=int2(pos.xy);
float3 mid=FsrRcasLoadF(p).rgb;
float3 c=float3(r,g,b);
if(protect>0 || hdr>0){
 float3 a0=FsrRcasLoadF(p+int2(-1,0)).rgb,a1=FsrRcasLoadF(p+int2(1,0)).rgb;
 float3 b0=FsrRcasLoadF(p+int2(0,-1)).rgb,b1=FsrRcasLoadF(p+int2(0,1)).rgb;
 float3 lo=min(mid,min(min(a0,a1),min(b0,b1)));
 float3 hi=max(mid,max(max(a0,a1),max(b0,b1)));
 float3 span=hi-lo;
 float edge=smoothstep(.08,.42,max(span.r,max(span.g,span.b)));
 // Suppress halos on already sharp outlines. Leave low-contrast detail alone.
 if(hdr>0) c=clamp(c,lo,hi);
 if(protect==0) edge=0;
 c=lerp(c,clamp(c,lo,hi),edge);
 c=lerp(c,mid,edge*.65);
}
float alpha=src.Load(int3(pos.xy,0)).a;
float amount=sharpness;
if(rgba>0){
 float a=min(FsrRcasLoadF(p+int2(1,0)).a,FsrRcasLoadF(p-int2(1,0)).a);
 float bmin=min(FsrRcasLoadF(p+int2(0,1)).a,FsrRcasLoadF(p-int2(0,1)).a);
 if(min(alpha,min(a,bmin))<.999) amount=0;
}
float3 color=lerp(mid,c,amount);
if(hdr>0){
 float3 t=saturate(color);
 color=min(65504.,t*t/max(1.e-6,1.-t*t));
}
dst[pos.xy]=float4(alpha==0?float3(0,0,0):color,alpha);
}

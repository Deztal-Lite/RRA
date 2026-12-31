// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <algorithm>
#include <cstdint>
#include <cstring>

namespace rra_png {
// RFC 1951 literal-only blocks for Sub-filtered RGB. Each call returns a
// byte-aligned portion of one raw DEFLATE stream. Python owns the zlib
// header, running Adler-32, PNG chunks and optional output digest.
struct Symbol {
    unsigned bits, length;
};
inline unsigned reverse(unsigned bits, unsigned n) {
    unsigned value=0;
    while(n--) { value=(value<<1)|(bits&1); bits>>=1; }
    return value;
}

// Build a canonical prefix code using two sorted queues. Coarsen weights
// if necessary so four literals plus seven pending bits fit a 64-bit word.
inline void codes(const unsigned* freq,Symbol* table) {
    struct Node { unsigned weight; int symbol, parent; };
    Node nodes[513];
    unsigned counts[15], next[15];
    // With at most 32768 bytes, shift 15 gives only unit weights (depth <=9).
    for(unsigned shift=0;;++shift) {
        int n=0;
        for(int i=0;i<=256;++i) if(freq[i])
            nodes[n++]={1+((freq[i]-1)>>shift),i,-1};
        std::sort(nodes,nodes+n,[](Node a,Node b){return a.weight<b.weight;});
        int leaf=0, merged=n, end=n;
        auto pop=[&](){
            return leaf<n && (merged>=end || nodes[leaf].weight<=nodes[merged].weight)
                   ? leaf++ : merged++;
        };
        while(end<2*n-1) {
            int a=pop(), b=pop();
            nodes[a].parent=nodes[b].parent=end;
            nodes[end++]={nodes[a].weight+nodes[b].weight,-1,-1};
        }
        // Parents always have higher indices, so walk backwards for depth.
        nodes[end-1].weight=0;
        bool retry=false;
        std::memset(counts,0,sizeof(counts));
        for(int i=end-2;i>=0;--i) {
            unsigned depth=nodes[nodes[i].parent].weight+1;
            if(depth>14) {retry=true; break;}
            nodes[i].weight=depth;
            if(i<n) {table[nodes[i].symbol].length=depth; ++counts[depth];}
        }
        if(!retry) break;
    }
    next[0]=0;
    for(unsigned j=1;j<=14;++j) next[j]=(next[j-1]+counts[j-1])<<1;
    for(unsigned i=0;i<=256;++i) {
        unsigned n=table[i].length;
        if(n) table[i].bits=reverse(next[n]++,n);
    }
}

inline unsigned block(const unsigned char* src,unsigned n,unsigned char* dst,bool last) {
    // Caller reserves n+16 bytes. An incompressible block needs n+5 at most.
    unsigned freq[257]={};
    freq[256]=1;
    for(unsigned i=0;i<n;++i) ++freq[src[i]];
    Symbol table[257]={};
    codes(freq,table);
    unsigned total=3+5+5+4+19*3+258*4;
    for(unsigned i=0;i<=256;++i) total+=freq[i]*table[i].length;
    if(total>=n*8) {
        dst[0]=static_cast<unsigned char>(last);
        dst[1]=static_cast<unsigned char>(n); dst[2]=static_cast<unsigned char>(n>>8);
        dst[3]=static_cast<unsigned char>(~n); dst[4]=static_cast<unsigned char>(~(n>>8));
        std::memcpy(dst+5,src,n);
        return n+5;
    }
    unsigned char* p=dst;
    uint64_t word=0;
    unsigned pending=0;
    auto push=[&](uint64_t bits,unsigned len) {
        word|=bits<<pending;
        pending+=len;
    };
    auto emit=[&]() {
        // x64 little-endian. The uncommitted tail lies in the reserved padding.
        std::memcpy(p,&word,8);
        p+=pending/8;
        word>>=(pending&~7u);
        pending&=7;
    };
    auto literal=[&](unsigned b) { push(table[b].bits,table[b].length); };
    push(last?5:4,3); // dynamic, BFINAL as requested
    push(0,5); push(0,5); push(15,4); // 257 literals, one distance, 19 lengths
    for(int i=0;i<19;++i) {push(i<3?0:4,3); emit();} // codes 0..15, no repeats
    for(int i=0;i<=256;++i) {push(reverse(table[i].length,4),4); emit();}
    push(reverse(1,4),4); emit(); // one unused distance symbol
    unsigned i=0;
    for(;i+4<=n;i+=4) {
        literal(src[i]); literal(src[i+1]); literal(src[i+2]); literal(src[i+3]);
        emit();
    }
    for(;i<n;++i) literal(src[i]);
    literal(256); emit();
    if(!last) push(0,3); // empty stored block for alignment between calls
    if(pending) {std::memcpy(p,&word,8); p+=(pending+7)/8;}
    if(!last) {*p++=0; *p++=0; *p++=255; *p++=255;}
    return static_cast<unsigned>(p-dst);
}
}

extern "C" __declspec(dllexport) int deflate_rgb(const unsigned char* src,unsigned n,
                                              unsigned char* dst,unsigned capacity,int last) {
    const unsigned chunk=32768;
    if(!src || !dst || !n || n>262144 || capacity<n+16*((n+chunk-1)/chunk) ||
       (last!=0 && last!=1)) return -2;
    // Do not allow the output header or speculative stores to change literals
    // after the histogram was computed. The caller supplies distinct arrays.
    auto a=reinterpret_cast<uintptr_t>(src), b=reinterpret_cast<uintptr_t>(dst);
    if(a<=b ? b-a<n : a-b<capacity) return -2;
    unsigned size=0;
    while(n) {
        unsigned len=std::min(n,chunk);
        size+=rra_png::block(src,len,dst+size,last && len==n);
        src+=len; n-=len;
    }
    return static_cast<int>(size);
}

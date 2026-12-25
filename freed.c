// freed: what deleting a folder would free, which du does not tell: clones and Time Machine snapshots share their blocks.
// cc -O2 -o "$SCRATCH/freed" freed.c && nice -n 15 "$SCRATCH/freed" folder ...
#include <sys/types.h>
#include <sys/stat.h>
#include <sys/attr.h>
#include <unistd.h>
#include <fts.h>
#include <stdio.h>
#include <string.h>
#include <stdint.h>
int main(int c,char**v){for(int i=1;i<c;i++){char*a[]={v[i],0};FTS*f=fts_open(a,FTS_PHYSICAL|FTS_NOCHDIR|FTS_XDEV,0);FTSENT*e;uint64_t p=0,t=0,n=0;
while((e=fts_read(f))){if(e->fts_info!=FTS_F)continue;struct attrlist l;memset(&l,0,sizeof l);l.bitmapcount=ATTR_BIT_MAP_COUNT;l.forkattr=ATTR_CMNEXT_PRIVATESIZE;
struct{uint32_t len;off_t s;}__attribute__((packed,aligned(4)))b;t+=e->fts_statp->st_blocks*512ULL;n++;if(!getattrlist(e->fts_accpath,&l,&b,sizeof b,FSOPT_ATTR_CMN_EXTENDED|FSOPT_NOFOLLOW))p+=b.s;}
fts_close(f);printf("%7.1f GB freed  %7.1f GB du  %8llu files  %s\n",p/1073741824.0,t/1073741824.0,n,v[i]);fflush(stdout);}}

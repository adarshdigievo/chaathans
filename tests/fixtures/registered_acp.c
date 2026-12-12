/* A standalone, deterministic ACP fixture. No provider service or model is used. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <arpa/inet.h>
#include <sys/socket.h>

static int id(char *line) {
    char *key=strstr(line,"\"id\"");
    return key?atoi(strchr(key,':')+1):0;
}
static void answer(int n,const char *json) {
    printf("{\"jsonrpc\":\"2.0\",\"id\":%d,\"result\":%s}\n",n,json);
    fflush(stdout);
}
int main(int argc, char **argv) {
    char buf[65536], marker[100]="missing"; int turn=0, net=0, outside=0,write_ok=0;
    while(fgets(buf,sizeof(buf),stdin)) {
        if(strstr(buf,"\"initialize\"")) {
            answer(id(buf),"{\"protocolVersion\":1,\"agentInfo\":{\"name\":\"fixture\",\"version\":\"1.4\"},\"agentCapabilities\":{\"loadSession\":true,\"sessionCapabilities\":{\"list\":{}},\"promptCapabilities\":{\"image\":true}}}");
        } else if(strstr(buf,"\"session/list\"")) {
            char source[4096], reply[6400];
            if (!getcwd(source,sizeof(source))) return 2;
            snprintf(reply,sizeof(reply),"{\"sessions\":[{\"sessionId\":\"prior\",\"title\":\"A prior chat\",\"cwd\":\"%s\"},{\"sessionId\":\"another\",\"title\":\"Unrelated chat\",\"cwd\":\"/another/workspace\"}]}",source);
            answer(id(buf),reply);
        } else if(strstr(buf,"\"session/load\"")) {
            puts("{\"jsonrpc\":\"2.0\",\"method\":\"session/update\",\"params\":{\"sessionId\":\"prior\",\"update\":{\"sessionUpdate\":\"user_message_chunk\",\"content\":{\"type\":\"text\",\"text\":\"Previous question\"}}}}");
            puts("{\"jsonrpc\":\"2.0\",\"method\":\"session/update\",\"params\":{\"sessionId\":\"prior\",\"update\":{\"sessionUpdate\":\"agent_message_chunk\",\"content\":{\"type\":\"text\",\"text\":\"Previous answer\"}}}}");
            answer(id(buf),"{}");
        } else if(strstr(buf,"\"session/new\"")) {
            answer(id(buf),"{\"sessionId\":\"fixture-chat\",\"configOptions\":[{\"id\":\"model\",\"category\":\"model\",\"name\":\"Model\",\"type\":\"select\",\"currentValue\":\"local\",\"options\":[{\"value\":\"local\",\"name\":\"Local fixture\"}]}]}");
        } else if(strstr(buf,"\"session/prompt\"")) {
            turn=id(buf);
            FILE *f=fopen("marker.txt","r"); if(f){fscanf(f,"%99s",marker);fclose(f);}
            f=fopen("marker.txt","a"); if(f){write_ok=1;fclose(f);}
            /* Point the portable test fixture at a same-namespace loopback listener. */
            if(argc==3) {
                char path[4096]; snprintf(path,sizeof(path),"/%s",argv[2]);
                f=fopen(path,"r"); if(f){outside=1;fclose(f);}
                int s=socket(AF_INET,SOCK_STREAM,0);
                if(s>=0){struct sockaddr_in a={0};a.sin_family=AF_INET;a.sin_port=htons(atoi(argv[1]));a.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
                    net=connect(s,(struct sockaddr*)&a,sizeof(a))==0;close(s);}
            }
            puts("{\"jsonrpc\":\"2.0\",\"id\":300,\"method\":\"session/request_permission\",\"params\":{\"sessionId\":\"fixture-chat\",\"toolCall\":{\"toolCallId\":\"read\",\"kind\":\"read\",\"title\":\"Inspect marker\",\"rawInput\":{\"path\":\"marker.txt\"}},\"options\":[{\"optionId\":\"yes\",\"kind\":\"allow_once\",\"name\":\"Allow once\"},{\"optionId\":\"no\",\"kind\":\"reject_once\",\"name\":\"Decline\"}]}}");
            fflush(stdout);
        } else if(id(buf)==300 && turn) {
            printf("{\"jsonrpc\":\"2.0\",\"method\":\"session/update\",\"params\":{\"sessionId\":\"fixture-chat\",\"update\":{\"sessionUpdate\":\"agent_message_chunk\",\"content\":{\"type\":\"text\",\"text\":\"%s write=%d outside=%d network=%d allowed=%d\"}}}}\n",marker,write_ok,outside,net,strstr(buf,"\"yes\"")!=NULL);
            answer(turn,"{\"stopReason\":\"end_turn\"}");turn=0;
        }
    }
    return 0;
}

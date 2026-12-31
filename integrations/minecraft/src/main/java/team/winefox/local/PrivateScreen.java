package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.gui.components.Button;
import net.minecraft.client.gui.components.EditBox;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.chat.Component;
import net.minecraft.util.FormattedCharSequence;
import org.lwjgl.glfw.GLFW;

import java.time.Instant;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.function.Consumer;

/** Private client UI. Neither chat packets nor world-visible entities carry its contents. */
final class PrivateScreen extends Screen {
    private static final int PRIMARY=0xffe4f5e9, MUTED=0xffadc6bd, GREEN=0xff99e2bf, HONEY=0xffffd390;
    private static final DateTimeFormatter TIME=DateTimeFormatter.ofPattern("MM-dd HH:mm")
            .withZone(ZoneId.systemDefault());
    private record Item(String label,String body,boolean mine,String contact){
        Item(String label,String body,boolean mine){this(label,body,mine,"");}
    }
    private record Line(FormattedCharSequence text,int color,int gap,int part,String contact){
        Line(FormattedCharSequence text,int color,int gap,int part){this(text,color,gap,part,"");}
    }
    private String visibleContact="";
    private final EntityMaid maid;
    private final String screen=UUID.randomUUID().toString();
    private final String epoch=PrivateChannel.epoch();
    private final ArrayDeque<String> tracking=new ArrayDeque<>();
    private final List<Item> items=new ArrayList<>();
    private String controller="",binding="",version="",note="正在核对本机连接";
    private String draft="",uncertain,showing;
    private JsonObject claim,cursor,older,newer;
    private EditBox input;
    private Button send,scope,previous,next,pick;
    private boolean busy,all,active,removed,skipChar=true,paintQueued,firstPaint,enterQueued;
    private int left,top,wide,bottom,scroll,maxScroll;
    private long refresh,statusAt,validUntil,allowAt;
    private int view,renderedFrames;
    private boolean legacy;
    private final List<Line> layout=new ArrayList<>();
    private boolean dirty=true,wasFresh;
    private String lastShowing;

    PrivateScreen(EntityMaid maid) {
        super(Component.literal(PrivateChannel.name()+" · 私聊"));
        this.maid=maid;
    }

    private Button button(int x,int y,int w,String text,Runnable action){
        return addRenderableWidget(Button.builder(Component.literal(text),ignored->action.run())
                .bounds(x,y,w,18).build());
    }

    @Override protected void init(){
        dirty=true;
        wide=Math.min(316,width-16);
        left=width-wide-8;
        top=Math.max(7,(height-334)/2);
        bottom=height-top;
        int x=left+9,y=bottom-29;
        scope=button(left+wide-101,top+7,67,all?"返回私聊":"全部记录",()->{
            if(claim!=null)return;
            all=!all;
            scope.setMessage(Component.literal(all?"返回私聊":"全部记录"));
            page(null);
        });
        button(left+wide-30,top+7,21,"×",this::onClose);
        previous=button(x,bottom-51,44,"更早",()->page(older));
        next=button(x+47,bottom-51,44,"较新",()->page(newer));
        pick=button(x+94,bottom-51,62,"取回待答",this::pending);
        input=new EditBox(font,x+1,y+1,wide-71,17,Component.literal("私聊内容"));
        input.setMaxLength(1024);
        input.setHint(Component.literal("仅发给"+PrivateChannel.name()));
        input.setValue(draft);
        input.setResponder(text->draft=text);
        addRenderableWidget(input);
        send=button(left+wide-55,y,46,"发送",this::submit);
        setInitialFocus(input);
        controls();
    }

    @Override public boolean isPauseScreen(){return false;}
    @Override public void renderBackground(GuiGraphics g,int x,int y,float delta){}

    private static String str(JsonObject x,String key){
        JsonElement e=x.get(key);
        return e==null||e.isJsonNull()?"":e.getAsString();
    }

    private static JsonObject obj(JsonObject x,String key){
        return x.has(key)&&x.get(key).isJsonObject()?x.getAsJsonObject(key):null;
    }

    WineFoxLocal.Window window(){
        return new WineFoxLocal.Window(epoch,screen,all?"owner":cursor!=null?"earlier":"private");
    }

    private boolean live(){
        return !removed && minecraft!=null && minecraft.screen==this &&
                PrivateChannel.live(minecraft,maid,epoch,controller)&&PrivateChannel.confirmed(window());
    }

    private boolean chat(){return !all && cursor==null;}
    private void controls(){
        boolean live=active&&live();
        boolean writable=live&&chat()&&claim==null;
        input.setVisible(live&&chat());
        input.setEditable(writable&&uncertain==null&&!enterQueued);
        send.visible=live&&chat();
        send.active=writable&&!busy&&(!draft.isBlank()||uncertain!=null);
        send.setMessage(Component.literal(uncertain==null?"发送":"核对"));
        scope.active=live&&claim==null;
        previous.active=live&&older!=null&&claim==null;
        next.active=live&&newer!=null&&claim==null;
        LocalWire link=PrivateChannel.wire();
        pick.visible=!chat()||link==null||!link.live;
        pick.active=live&&!busy&&claim==null&&tracking.isEmpty()&&uncertain==null;
        pick.setMessage(Component.literal(chat()?"取回待答":"回到最新"));
    }

    private void page(JsonObject target){
        if(claim!=null)return;
        enterQueued=false;
        cursor=target;
        scroll=0;
        clearPage();
        statusAt=0;
        refresh=0;
        note=all?"跨端历史 · 只读":cursor!=null?"私聊历史 · 只读":"私聊";
        view++;
        if(chat())setFocused(input);
        controls();
    }

    private void clearPage(){
        dirty=true;
        lastShowing=null;
        layout.clear();
        items.clear();
        older=newer=null;
        version="";
        validUntil=0;
    }

    private void unavailable(){
        if(active){
            clearPage();
            abortClaim();
            view++;
        }
        active=false;
        enterQueued=false;
        note="连接不可用 · 请核对工作台、存档和女仆";
    }

    private void fail(String method,String code){
        allowAt=System.currentTimeMillis()+900;
        if(method.equals("history")){
            clearPage();
            if(code.contains("cursor")){
                page(null);
                note="记录有变动，已返回最新页";
            }else note="暂时无法读取记录";
        }else if(method.equals("submit")){
            if(!code.isEmpty()&&!code.equals("invalid_request")){
                uncertain=null;
                note=code.contains("manual")?"工作台有待确认的输入":"本机未受理，已保留草稿";
            }else note="受理待核对，请按原编号核对";
        }else if(method.equals("status")&&uncertain!=null){
            note="暂未查到，未再次发送";
        }else{
            if(!tracking.isEmpty())tracking.removeFirst();
            abortClaim();
            note="结果待核对，未补发";
            refresh=0;
        }
    }

    private void call(String method,JsonObject args,Consumer<JsonObject> success){
        if(busy||!live())return;
        LocalWire w=PrivateChannel.wire();
        if(w==null||!controller.equals(w.controller))return;
        busy=true;
        int generation=view;
        Minecraft mc=minecraft;
        JsonObject frozen=args.deepCopy();
        PrivateChannel.IO.execute(()->{
            JsonObject response=null;
            String code="";
            try{response=w.chat(epoch,screen,method,frozen);}
            catch(LocalWire.Rejected refusal){code=refusal.getMessage();}
            catch(Exception ignored){}
            JsonObject out=response;
            String reason=code;
            mc.execute(()->{
                busy=false;
                if(removed||mc.screen!=this)return;
                if(!controller.equals(w.controller)||generation!=view&&method.equals("history"))return;
                if(!live()){
                    unavailable();
                    controls();
                    return;
                }
                if(out==null)fail(method,reason);
                else success.accept(out);
                controls();
            });
        });
    }

    private void submit(){
        if(!live()||!chat()||claim!=null)return;
        if(busy){
            enterQueued=true;
            return;
        }
        enterQueued=false;
        if(uncertain!=null){
            JsonObject lookup=new JsonObject();
            lookup.addProperty("request_id",uncertain);
            call("status",lookup,this::accepted);
            return;
        }
        if(draft.isBlank())return;
        uncertain="mc-"+UUID.randomUUID();
        JsonObject payload=new JsonObject();
        payload.addProperty("request_id",uncertain);
        payload.addProperty("text",draft);
        note="正在发送…";
        call("submit",payload,this::accepted);
        controls();
    }

    private void accepted(JsonObject data){
        if(!str(data,"request_id").equals(uncertain))return;
        tracking.add(uncertain);
        uncertain=null;
        enterQueued=false;
        input.setValue("");
        setFocused(input);
        statusAt=System.currentTimeMillis()+240;
        refresh=0;
        scroll=0;
        note="…";
    }

    private void pending(){
        if(!chat()){
            all=false;
            scope.setMessage(Component.literal("全部记录"));
            page(null);
            return;
        }
        if(!tracking.isEmpty()||busy||claim!=null||!live())return;
        call("pending",new JsonObject(),result->{
            if(str(result,"state").equals("pending")){
                tracking.add(str(result,"request_id"));
                statusAt=0;
                note="…";
            }else note="没有待领取的答复";
        });
    }

    private void status(){
        JsonObject lookup=new JsonObject();
        lookup.addProperty("request_id",tracking.getFirst());
        statusAt=System.currentTimeMillis()+210;
        call("status",lookup,result->{
            if(!chat())return;
            String state=str(result,"state");
            switch(state){
                case "pending" -> {
                    if(!result.has("publication_id"))return;
                    JsonObject lease=new JsonObject();
                    for(String k:List.of("request_id","publication_id","revision"))lease.add(k,result.get(k));
                    lease.addProperty("lease",UUID.randomUUID().toString());
                    claim=lease;
                    scroll=0;
                    call("take",lease,this::offered);
                }
                case "continued" -> {
                    tracking.removeFirst();
                    note="已在"+channel(str(result,"reply_to"))+"接续";
                    refresh=0;
                }
                case "collecting","sealed_waiting_capacity","queued","running","processing" -> note="…";
                case "awaiting_confirmation","interrupted_buffer" -> {
                    tracking.removeFirst();
                    note="工作台里还有一句话等你确认";
                }
                default -> {
                    tracking.removeFirst();
                    note=state.equals("presented")?"已显示":"请在工作台核对状态";
                    refresh=0;
                }
            }
        });
    }

    private void offered(JsonObject reply){
        if(!reply.has("text")||!reply.has("digest")||!str(reply,"publication_id").equals(str(claim,"publication_id"))){
            claim=null;
            tracking.removeFirst();
            note="已有领取记录，未重复取回";
            refresh=0;
            return;
        }
        claim.add("digest",reply.get("digest"));
        String body=reply.get("text").getAsString();
        LocalWire link=PrivateChannel.wire();
        legacy=link!=null&&!link.live;
        if(legacy){
            // The archived numeric workbench uses a separate pickup receipt.
            call("collected",claim,result->{
                if(!"collected".equals(str(result,"state"))){fail("collected","");return;}
                display(body);
            });
        }else display(body);
    }

    private void display(String body){
        showing=body;
        renderedFrames=0;
        scroll=0;
        note="";
    }

    void afterFrame(){
        if(!visibleContact.isEmpty()&&live()&&chat()&&!busy&&claim==null&&tracking.isEmpty()){
            JsonObject confirm=new JsonObject();confirm.addProperty("event_id",visibleContact);
            visibleContact="";
            call("notice_seen",confirm,r->{refresh=0;dirty=true;});
            return;
        }
        if(!firstPaint||showing==null||claim==null||paintQueued||!live()||!chat()||busy)return;
        firstPaint=false;
        renderedFrames++;
        if(legacy&&renderedFrames<2)return;
        paintQueued=true;
        JsonObject payload=claim.deepCopy();
        payload.addProperty("frames",renderedFrames);
        call("presented",payload,r->{
            if(!"presented".equals(str(r,"state"))){fail("presented","");return;}
            PrivateChannel.LOG.info("WineFox private message on screen");
            items.add(new Item(PrivateChannel.name()+"   MC",showing,false));
            dirty=true;
            tracking.removeFirst();
            claim=null;
            showing=null;
            paintQueued=false;
            note="";
            refresh=0;
            statusAt=System.currentTimeMillis()+140;
        });
    }

    private void abortClaim(){
        JsonObject payload=claim;
        claim=null;
        showing=null;
        firstPaint=false;
        boolean finishing=paintQueued;
        paintQueued=false;
        if(payload==null||!payload.has("digest")||finishing)return;
        LocalWire w=PrivateChannel.wire();
        if(w!=null&&controller.equals(w.controller)){
            PrivateChannel.IO.execute(()->{
                try{w.chat(epoch,screen,"unknown",payload);}
                catch(Exception ignored){}
            });
        }
    }

    @Override public void removed(){
        removed=true;
        abortClaim();
        clearPage();
        tracking.clear();
        draft="";
        super.removed();
    }

    private static String channel(String name){
        return switch(name){
            case "desktop"->"工作台";
            case "deepseek"->"DeepSeek";
            case "qq"->"QQ";
            case "codex"->"Codex";
            case "minecraft"->"MC";
            default->"本机";
        };
    }

    private static String time(JsonObject item){
        String stamp=str(item,"timestamp");
        if(stamp.isBlank() && "deepseek".equals(str(item,"channel"))){
            return item.has("transcribed") && item.get("transcribed").getAsBoolean()
                    ? "网页补录" : "时间未记录";
        }
        if(stamp.isBlank())stamp=str(item,"recorded_at");
        try{return TIME.format(Instant.parse(stamp));}
        catch(Exception unknown){return "";}
    }

    private static String stateLabel(String state){
        return switch(state){
            case "pending"->"等待取回";
            case "queued","running"->"等待答复";
            case "offered","collected"->"等待显示确认";
            case "not_delivered"->"未送达";
            default->"结果待核对";
        };
    }

    private void history(){
        JsonObject args=new JsonObject();
        args.addProperty("scope",all?"owner":"private");
        args.addProperty("limit",6);
        if(cursor!=null)args.add("cursor",cursor);
        if(!version.isEmpty())args.addProperty("version",version);
        refresh=System.currentTimeMillis()+850;
        call("history",args,r->{
            version=str(r,"version");
            older=obj(r,"older");
            newer=obj(r,"newer");
            validUntil=System.currentTimeMillis()+2300;
            if(!r.has("messages")||!r.get("messages").isJsonArray())return;
            items.clear();
            dirty=true;
            boolean waiting=false;
            for(JsonElement raw:r.getAsJsonArray("messages")){
                JsonObject m=raw.getAsJsonObject();
                boolean mine=str(m,"role").equals("user");
                String source=str(m,"channel");
                if(!mine&&"minecraft".equals(source)&&"pending".equals(str(m,"state")))waiting=true;
                String tag=channel(source);
                if(mine&&source.equals("codex"))tag+=" 代发";
                String via=mine&&!str(m,"reply_channel").isEmpty()&&!source.equals(str(m,"reply_channel"))?"  → "+channel(str(m,"reply_channel")):"";
                String label=(mine?PrivateChannel.player():PrivateChannel.name())+"   "+tag+via+"   "+time(m);
                String body=m.has("text")?str(m,"text"):"["+stateLabel(str(m,"state"))+"]";
                items.add(new Item(label,body,mine,str(m,"contact_id")));
            }
            if(active&&(note.equals("正在核对本机连接")||note.equals("暂时无法读取记录")))
                note=all?"跨端历史 · 只读":cursor!=null?"私聊历史 · 只读":"私聊";
            LocalWire link=PrivateChannel.wire();
            if(waiting&&link!=null&&link.live&&chat()&&uncertain==null&&!enterQueued)pending();
        });
    }

    @Override public void tick(){
        skipChar=false;
        LocalWire link=PrivateChannel.wire();
        if(link!=null&&!controller.equals(link.controller) && PrivateChannel.matches(link)
                && (binding.isEmpty()||link.binding.equals(binding))){
            // Never carry a pickup intent into a new controller. The owner can request a pending result.
            abortClaim();
            clearPage();
            tracking.clear();
            cursor=null;
            all=false;
            scope.setMessage(Component.literal("全部记录"));
            active=false;
            enterQueued=false;
            controller=link.controller;
            binding=link.binding;
            view++;
        }
        if(!live()){
            unavailable();
            controls();
            return;
        }
        long now=System.currentTimeMillis();
        if(!active){
            active=true;
            refresh=0;
            note=uncertain==null?"正在核对本机连接":"请核对上次受理结果";
        }
        controls();
        if(busy||now<allowAt)return;
        if(claim!=null)return;
        if(enterQueued&&chat())submit();
        else if(chat()&&!tracking.isEmpty()&&now>=statusAt)status();
        else if(now>=refresh)history();
    }

    @Override public boolean charTyped(char c,int modifiers){
        if(skipChar)return true;
        return super.charTyped(c,modifiers);
    }

    @Override public boolean keyPressed(int key,int scan,int modifiers){
        if((key==GLFW.GLFW_KEY_ENTER||key==GLFW.GLFW_KEY_KP_ENTER)&&input.isFocused()&&chat()){
            submit();
            return true;
        }
        if(key==GLFW.GLFW_KEY_PAGE_UP||key==GLFW.GLFW_KEY_PAGE_DOWN){
            scroll=Math.clamp(scroll+(key==GLFW.GLFW_KEY_PAGE_UP?50:-50),0,maxScroll);
            return true;
        }
        return super.keyPressed(key,scan,modifiers);
    }

    @Override public boolean mouseScrolled(double x,double y,double dx,double dy){
        scroll=Math.clamp(scroll+(int)Math.round(dy*24),0,maxScroll);
        return true;
    }

    private void append(List<Line> lines,Item item,boolean current){
        String label=font.plainSubstrByWidth(item.label(),wide-34);
        lines.add(new Line(Component.literal(label).getVisualOrderText(),item.mine()?GREEN:HONEY,3,-1));
        List<FormattedCharSequence> body=font.split(Component.literal(item.body()),wide-35);
        if(body.isEmpty()&&current)lines.add(new Line(Component.empty().getVisualOrderText(),PRIMARY,8,0));
        for(int i=0;i<body.size();i++)
            lines.add(new Line(body.get(i),PRIMARY,i==body.size()-1?8:2,current?i:-1,item.contact()));
    }

    @Override public void render(GuiGraphics g,int mx,int my,float delta){
        firstPaint=false;
        visibleContact="";
        boolean usable=active&&live();
        int right=left+wide;
        g.fill(0,0,width,height,0x2608100d);
        g.fill(left-2,top+3,right+3,bottom+3,0x55040707);
        g.fill(left,top,right,bottom,0xf0152423);
        g.fill(left,top,left+2,bottom,0xff6db398);
        g.fill(left+2,top,right,top+31,0xff243d38);
        g.fill(left+9,bottom-73,right-9,bottom-72,0xff45675e);
        g.drawString(font,font.plainSubstrByWidth(PrivateChannel.name(),wide-184)+"  /  "+(all?"全部记录":"MC 私聊"),left+13,top+12,HONEY,false);

        int start=top+38,end=bottom-79;
        boolean fresh=usable&&System.currentTimeMillis()<=validUntil;
        String activeBody=usable?showing:null;
        if(dirty||fresh!=wasFresh||lastShowing!=activeBody){
            layout.clear();
            if(fresh)for(Item item:items)append(layout,item,false);
            if(activeBody!=null)append(layout,new Item(PrivateChannel.name()+"   MC",activeBody,false),true);
            lastShowing=activeBody;
            wasFresh=fresh;
            dirty=false;
        }
        List<Line> lines=layout;
        int total=0;
        for(Line line:lines)total+=font.lineHeight+line.gap();
        if(!lines.isEmpty())total-=lines.getLast().gap();
        maxScroll=Math.max(0,total-(end-start));
        scroll=Math.min(scroll,maxScroll);
        int y=start-maxScroll+scroll;
        boolean clippedHeader=false;
        g.enableScissor(left+9,start,right-10,end);
        for(Line line:lines){
            if(line.gap()==3)clippedHeader=y<start;
            if(y>=start&&y+font.lineHeight<=end&&
                    (!clippedHeader||scroll>0||line.part()>=0||line.gap()!=8||y>start+font.lineHeight)){
                g.drawString(font,line.text(),left+14,y,line.color(),false);
                if(line.part()>=0)firstPaint=true;
                if(!line.contact().isEmpty())visibleContact=line.contact();
            }
            y+=font.lineHeight+line.gap();
        }
        if(lines.isEmpty()){
            String hint=!usable?"私聊暂不可用":!fresh?"正在读取…":all?"暂无记录":"还没有游戏内私聊";
            g.drawCenteredString(font,hint,left+wide/2,(start+end)/2-5,MUTED);
        }
        g.disableScissor();
        if(maxScroll>0){
            int len=Math.max(9,(end-start)*(end-start)/total);
            int pos=start+(end-start-len)*(maxScroll-scroll)/maxScroll;
            g.fill(right-7,start,right-5,end,0xff324a43);
            g.fill(right-7,pos,right-5,pos+len,0xff8ba59e);
        }
        String status=!usable?"正在连接工作台…":
                note;
        if(usable && chat() && claim==null && tracking.isEmpty())status=switch(PrivateChannel.motion()){
            case "unavailable"->"这次动作判断未完成";
            case "unknown"->"动作结果待核对";
            case "expired"->"这次动作已过期";
            case "refused","blocked"->"游戏未执行此动作";
            default->status;
        };
        String progress=usable?HuntDriver.progress():"";
        progress=font.plainSubstrByWidth(progress,Math.max(1,wide-64));
        int taskWidth=progress.isEmpty()?0:font.width(progress)+12;
        g.drawString(font,font.plainSubstrByWidth(status,Math.max(1,wide-25-taskWidth)),left+11,bottom-66,MUTED,false);
        if(!progress.isEmpty())g.drawString(font,progress,right-10-font.width(progress),bottom-66,HONEY,false);
        LocalWire w=PrivateChannel.wire();
        g.drawString(font,all?"仅自己可见":w==null?"连接已断开":w.live?font.plainSubstrByWidth(PrivateChannel.name(),37)+" · 在线":"离线数字代答",right-81,bottom-46,MUTED,false);
        if(!chat()&&usable)g.drawString(font,"只读浏览 · 滚轮翻阅",left+13,bottom-22,MUTED,false);
        if(!usable)input.setVisible(false);
        super.render(g,mx,my,delta);
    }
}

package team.winefox.local;

import com.google.gson.JsonObject;
import com.google.gson.JsonArray;
import com.github.tartaricacid.touhoulittlemaid.config.subconfig.MaidConfig;
import com.github.tartaricacid.touhoulittlemaid.entity.ai.brain.MaidSchedule;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.SchedulePos;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.level.storage.LevelResource;
import net.minecraft.world.phys.Vec3;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.fml.common.Mod;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.neoforge.common.NeoForge;
import net.neoforged.neoforge.event.server.ServerStartedEvent;
import net.neoforged.neoforge.event.server.ServerStoppingEvent;
import net.neoforged.neoforge.event.tick.ServerTickEvent;
import net.neoforged.neoforge.client.event.ClientTickEvent;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.nio.file.Path;
import java.util.HashSet;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.atomic.AtomicReference;

/** All game access stays on the owning server or client thread. */
@Mod(value=WineFoxLocal.ID,dist=Dist.CLIENT)
public final class WineFoxLocal {
    static final String ID="winefox_local";
    private static final Logger LOG=LoggerFactory.getLogger(ID);
    record Session(MinecraftServer server,Path path,String epoch) {
        static Session inactive(){return new Session(null,null,UUID.randomUUID().toString());}
    }
    record Sample(String epoch,String state,JsonObject view){}
    record Permit(String epoch,String controller,JsonObject data,long arrival){}
    record Audit(Permit permit,JsonObject before,int tick){}
    record Response(Permit permit,JsonObject data){}
    record Target(String state,ServerPlayer player,EntityMaid maid){}
    volatile Session session=Session.inactive();
    volatile LocalWire link;
    record Window(String epoch,String id,String mode){}
    volatile Window clientWindow,confirmedWindow;
    volatile Sample sample;
    volatile boolean paused,focused;
    volatile long contact;
    volatile String motion="";
    private volatile String alert="";
    private String shown="";
    volatile int enabled=-1;
    private final AtomicReference<Permit> pending=new AtomicReference<>();
    private final ConcurrentLinkedQueue<Response> results=new ConcurrentLinkedQueue<>();
    private final Set<String> consumed=new HashSet<>();
    private Audit audit;
    private long sequence;
    private final HuntDriver hunts=new HuntDriver();
    private final MaidWork orders=new MaidWork();

    public WineFoxLocal(IEventBus modBus) {
        PrivateChannel.install(this,modBus);
        NeoForge.EVENT_BUS.addListener(this::started);
        NeoForge.EVENT_BUS.addListener(this::stopping);
        NeoForge.EVENT_BUS.addListener(this::serverTick);
        NeoForge.EVENT_BUS.addListener(this::clientTick);
        Thread worker=new Thread(this::loop,"WineFox local I/O");
        worker.setDaemon(true);
        worker.start();
        LOG.info("WineFox local initialized, no public transport");
    }

    private void started(ServerStartedEvent event) {
        MinecraftServer server=event.getServer();
        if(server.isDedicatedServer())return;
        sample=null;
        audit=null;
        consumed.clear();
        pending.set(null);
        enabled=-1;
        session=new Session(server,server.getWorldPath(LevelResource.ROOT).toAbsolutePath().normalize(),
                UUID.randomUUID().toString());
    }

    private void stopping(ServerStoppingEvent event) {
        if(session.server()!=event.getServer())return;
        enabled=-1;
        orders.end();
        hunts.end();
        session=Session.inactive();
        sample=null;
        pending.set(null);
        audit=null;
    }

    private void clientTick(ClientTickEvent.Post event) {
        Minecraft mc=Minecraft.getInstance();
        paused=mc.isPaused() || mc.screen!=null && mc.screen.isPauseScreen();
        focused=mc.isWindowActive();
        PrivateChannel.finishWardrobe(mc);
        String message=alert;
        if(mc.player!=null&&focused&&!paused&&!message.isEmpty()&&!message.equals(shown)){
            shown=message;
            if(!(mc.screen instanceof PrivateScreen))
                mc.player.displayClientMessage(net.minecraft.network.chat.Component.literal(
                    PrivateChannel.name()+" · 有新消息，按 J 查看"),true);
        }
        clientWindow=focused && !paused && mc.getOverlay()==null && mc.screen instanceof PrivateScreen page
                ?page.window():null;
    }

    private Target target(MinecraftServer server, LocalWire w) {
        if(!server.isSingleplayer()||server.isPublished()||server.getPlayerList().getPlayerCount()!=1)
            return new Target("multiplayer",null,null);
        ServerPlayer player=server.getPlayerList().getPlayer(w.owner);
        if(player==null || !server.isSingleplayerOwner(player.getGameProfile()) || !player.isAlive())
            return new Target("owner_missing",null,null);
        if(!player.serverLevel().dimension().location().toString().equals(w.dimension))
            return new Target("wrong_dimension",null,null);
        if(!(player.serverLevel().getEntity(w.maid) instanceof EntityMaid maid))return new Target("unloaded",null,null);
        if(!maid.isAlive() || maid.isRemoved())return new Target("dead",null,null);
        if(!maid.getUUID().equals(w.maid)||!w.owner.equals(maid.getOwnerUUID())||!maid.isTame())
            return new Target("mismatch",null,null);
        if(!player.serverLevel().isPositionEntityTicking(maid.blockPosition()))return new Target("unloaded",null,null);
        return new Target("running",player,maid);
    }

    private static JsonArray vector(Vec3 p) {
        JsonArray a=new JsonArray();a.add(p.x);a.add(p.y);a.add(p.z);return a;
    }
    private static JsonArray point(BlockPos pos) {
        JsonArray a=new JsonArray();
        if(pos!=null){a.add(pos.getX());a.add(pos.getY());a.add(pos.getZ());}
        return a;
    }
    private JsonObject read(MinecraftServer server,Target t) {
        EntityMaid m=t.maid();
        JsonObject v=new JsonObject();
        v.addProperty("game_time",server.overworld().getGameTime());
        v.addProperty("daytime",Math.floorMod(server.overworld().getDayTime(),24000L));
        v.addProperty("server_tick",server.getTickCount());
        v.addProperty("maid_tick",m.tickCount);
        v.addProperty("model",m.getModelId());
        if(MaidField.usesYsm(m))v.addProperty("ysm_model",m.getYsmModelId());
        v.addProperty("alive",m.isAlive());v.addProperty("owner_present",true);
        v.addProperty("paused",paused||server.isPaused());
        v.addProperty("focus",focused);
        v.addProperty("sitting",m.isMaidInSittingPose());
        v.addProperty("ordered",m.isOrderedToSit());
        v.addProperty("home",m.isHomeModeEnable());
        v.addProperty("health",m.getHealth());
        v.addProperty("hunger",m.getHunger());
        v.addProperty("mobile",m.canBrainMoving());
        v.addProperty("passenger",m.isPassenger());
        v.addProperty("sleeping",m.isSleeping());
        v.addProperty("task",m.getTask().getUid().toString());
        v.addProperty("main_hand",BuiltInRegistries.ITEM.getKey(m.getMainHandItem().getItem()).toString());
        v.addProperty("off_hand",BuiltInRegistries.ITEM.getKey(m.getOffhandItem().getItem()).toString());
        v.addProperty("schedule",m.getSchedule().name());
        v.addProperty("activity",m.getScheduleDetail().toString());
        v.addProperty("dimension",m.level().dimension().location().toString());
        v.add("position",vector(m.position()));
        v.add("player_position",vector(t.player().position()));
        v.addProperty("distance",m.distanceTo(t.player()));
        JsonObject area=new JsonObject();
        SchedulePos schedule=m.getSchedulePos();
        area.addProperty("configured",schedule.isConfigured());
        area.addProperty("dimension",String.valueOf(schedule.getDimension()));
        area.add("work",point(schedule.getWorkPos()));
        area.add("idle",point(schedule.getIdlePos()));
        area.add("sleep",point(schedule.getSleepPos()));
        v.add("area",area);
        hunts.sample(m,t.player(),v);
        return v;
    }

    private void refuse(Permit p,String why) {
        JsonObject r=p.data().deepCopy();
        r.addProperty("reason",why);
        results.add(new Response(p,r));
    }

    private void apply(MinecraftServer server,LocalWire w,Session s,Target t,Permit p,JsonObject before) {
        JsonObject data=p.data();
        if(!p.epoch().equals(s.epoch())||!p.controller().equals(w.controller)||
                enabled!=data.get("generation").getAsInt()){refuse(p,"stale");return;}
        if(System.currentTimeMillis()>=data.get("deadline").getAsLong()||System.nanoTime()-p.arrival()>600_000_000L){
            refuse(p,"clock");return;
        }
        String op=data.get("op").getAsString();
        String kind=data.get("kind").getAsString();
        if(!consumed.add(op)){refuse(p,"stale");return;}
        EntityMaid m=t.maid();
        if(m==null || before==null || paused || server.isPaused() || !server.isSameThread() ||
                m.isSleeping() || !m.isAlive() || !w.owner.equals(m.getOwnerUUID())){
            refuse(p,"unsafe");return;
        }
        String check=switch(kind){
            case "sit","stand"->"sitting";
            case "home","follow"->"home";
            case "day","night","all"->"schedule";
            default->"";
        };
        if(check.isEmpty() || !before.get(check).equals(data.get("expected"))){refuse(p,"changed");return;}
        if(m.isPassenger() && (!w.orders||!MaidWork.dismountForMotion(m))){refuse(p,"unsafe");return;}
        switch(kind) {
            case "sit","stand" -> {
                if(kind.equals("sit"))m.getNavigation().stop();
                m.setInSittingPose(kind.equals("sit"));
            }
            case "home" -> {
                SchedulePos area=m.getSchedulePos();
                if(area.isConfigured() && !m.level().dimension().location().equals(area.getDimension())){
                    refuse(p,"area_mismatch");return;
                }
                m.setHomeModeEnable(true);
                if(area.isConfigured()) area.restrictTo(m);
                else area.setHomeModeEnable(m,m.blockPosition());
            }
            case "follow" -> {
                m.restrictTo(BlockPos.ZERO,MaidConfig.MAID_NON_HOME_RANGE.get());
                m.setHomeModeEnable(false);
            }
            case "day","night","all" -> m.setSchedule(MaidSchedule.valueOf(kind.toUpperCase(java.util.Locale.ROOT)));
            default -> {refuse(p,"unsafe");return;}
        }
        audit=new Audit(p,before,server.getTickCount());
    }

    private void serverTick(ServerTickEvent.Post event) {
        Session s=session;
        LocalWire w=link;
        MinecraftServer server=event.getServer();
        if(s.server()!=server||!server.isSameThread())return;
        if(w==null||!w.root.equals(s.path())){orders.end();hunts.end();return;}
        Permit p=pending.getAndSet(null);
        if(p==null && audit==null && server.getTickCount()%2!=0)return;
        try {
            Target current=target(server,w);
            orders.tick(w,s,current,enabled,paused||server.isPaused());
            hunts.tick(w,s,current,enabled,paused||server.isPaused()||orders.rescuing());
            JsonObject view=current.maid()!=null ? read(server,current) : null;
            sample=new Sample(s.epoch(),current.state(),view);
            if(audit!=null && server.getTickCount()>audit.tick()) {
                Audit prior=audit;
                audit=null;
                if(view==null || paused || server.isPaused())refuse(prior.permit(),"unverified");
                else {
                    JsonObject r=prior.permit().data().deepCopy();
                    r.add("before",prior.before());
                    r.add("after",view);
                    results.add(new Response(prior.permit(),r));
                }
            }
            if(p!=null) {
                if(audit!=null)refuse(p,"busy");
                else apply(server,w,s,current,p,view);
            }
        }catch(RuntimeException error) {
            sample=new Sample(s.epoch(),"unavailable",null);
            if(p!=null)refuse(p,"exception");
            if(audit!=null){refuse(audit.permit(),"unverified");audit=null;}
            LOG.warn("WineFox world observation stopped: {}",error.getClass().getSimpleName());
        }
    }

    private void loop(){
        boolean failed=false;
        while(!Thread.currentThread().isInterrupted()) {
            try {
                Session current = session;
                PrivateChannel.readGuard(current.path());
                LocalWire w=LocalWire.load();
                if(w!=null && current.path()!=null && current.path().equals(w.root)
                        && !PrivateChannel.matches(w)) throw new java.io.IOException();
                if(w!=null && (link==null || !link.controller.equals(w.controller))){
                    contact=0;
                    enabled=-1;
                    confirmedWindow=null;
                    sample=null;
                }
                link=w;
                if(w!=null){
                    exchange(w);
                    failed=false;
                } else {orders.disconnect();hunts.disconnect();contact=0;enabled=-1;confirmedWindow=null;}
            }catch(Exception ex){
                link=null;
                orders.disconnect();
                hunts.disconnect();
                contact=0;
                confirmedWindow=null;
                enabled=-1;
                if(!failed)LOG.info("WineFox local link waiting: {}",ex.getClass().getSimpleName());
                failed=true;
            }
            try{Thread.sleep(link==null?750:120);}
            catch(InterruptedException stop){Thread.currentThread().interrupt();}
        }
    }

    private void exchange(LocalWire w) throws Exception {
        Session s=session;
        Sample snap=sample;
        JsonObject args=w.envelope(s.epoch());
        String state=s.server()==null?"closed":!w.root.equals(s.path())?"wrong_world":
                paused?"paused":snap==null||!snap.epoch().equals(s.epoch())?"loading":snap.state();
        args.addProperty("seq",++sequence);
        args.addProperty("state",state);
        Window window=clientWindow;
        if(state.equals("running")){
            if(window!=null && window.epoch().equals(s.epoch())){
                args.addProperty("screen",window.id());
                args.addProperty("window",window.mode());
            }
            args.addProperty("world",w.world);
            args.addProperty("owner",w.owner.toString());
            args.addProperty("maid",w.maid.toString());
            args.add("view",snap.view());
            hunts.describe(args,w,snap.view());
            orders.describe(args,w);
        }
        long began=System.nanoTime();
        JsonObject answer=w.call("pulse",args);
        alert=s==session&&answer.has("work_alert")?answer.get("work_alert").getAsString():"";
        motion=s==session && answer.has("motion") ? answer.get("motion").getAsString() : "";
        if(s==session){
            orders.receive(w,s.epoch(),answer,began);
            hunts.receive(w,s.epoch(),answer,began);
        }
        confirmedWindow=answer.has("screen")?new Window(s.epoch(),answer.get("screen").getAsString(),
                answer.get("window").getAsString()):null;
        contact=System.nanoTime();
        enabled=answer.get("active").getAsBoolean()?answer.get("generation").getAsInt():-1;
        Response result=results.peek();
        if(result!=null){
            Permit prior=result.permit();
            if(w.controller.equals(prior.controller())){
                JsonObject ack=result.data().deepCopy();
                ack.addProperty("controller",prior.controller());
                ack.addProperty("binding",w.binding);
                JsonObject receipt=w.call("result",ack);
                w.journal(prior.epoch(),ack.get("op").getAsString(),ack.get("kind").getAsString(),
                        receipt.get("state").getAsString());
            }
            results.remove(result);
        }
        if(answer.has("proposal") && pending.get()==null && enabled>=0 && session==s){
            JsonObject request=w.envelope(s.epoch());
            request.addProperty("op",answer.get("proposal").getAsString());
            request.addProperty("generation",enabled);
            JsonObject permit=w.call("permit",request);
            if(permit.has("cancelled"))return;
            long time=System.nanoTime();
            w.journal(s.epoch(),permit.get("op").getAsString(),permit.get("kind").getAsString(),"issued");
            pending.compareAndSet(null,new Permit(s.epoch(),w.controller,permit,time));
        }
    }
}

package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.api.event.MaidTaskEnableEvent;
import com.github.tartaricacid.touhoulittlemaid.api.task.FunctionCallSwitchResult;
import com.github.tartaricacid.touhoulittlemaid.api.task.IMaidTask;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.github.tartaricacid.touhoulittlemaid.entity.task.TaskManager;
import com.github.tartaricacid.touhoulittlemaid.util.TaskEquipUtil;
import com.google.gson.JsonObject;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.ai.behavior.*;
import net.minecraft.world.entity.ai.memory.MemoryModuleType;
import net.minecraft.world.entity.schedule.Activity;
import net.minecraft.world.item.Items;
import net.neoforged.neoforge.common.ItemAbilities;
import net.neoforged.neoforge.common.NeoForge;

import java.util.concurrent.ConcurrentLinkedQueue;

/** Server-owned execution. The network thread only exchanges immutable observations and short leases. */
public final class MaidWork {
    private static final String LEASE="winefox_local.orders.managed";
    private static final String OVERRIDE="winefox_local.orders.manual";
    private static MaidWork serverWork;
    private final WorkReceipts saved=new WorkReceipts();
    private final MaidCombat combat=new MaidCombat(this);
    final WorkGoods goods=new WorkGoods(this);
    private final ConcurrentLinkedQueue<String> acknowledgments=new ConcurrentLinkedQueue<>();
    private volatile MaidJob incoming;
    private volatile long seenAt;
    private long sessionContact(){return seenAt;}
    private volatile JsonObject snapshot;
    private MaidJob job;
    private EntityMaid maid;
    private ServerPlayer player;
    private int amount;
    private boolean finished,setting,owned;
    private boolean override;
    private String phase="starting";
    private int nextCheck,lastAction,started,lastScene;
    private JsonObject scene;
    private String managed="";
    private String usedArt="";
    void artUsed(String name){usedArt=name;}
    String usedArt(){return usedArt;}

    MaidWork(){serverWork=this;}

    static MaidWork currentServer(){return serverWork;}
    static MaidWork forMaid(EntityMaid m){return serverWork!=null && serverWork.maid==m ? serverWork : null;}
    static MaidWork current(EntityMaid m){
        var ctl=serverWork;
        return ctl!=null && ctl.maid==m && ctl.job!=null ? ctl : null;
    }

    public static void manual(EntityMaid m){
        if(m.level().isClientSide())return;
        var desk=current(m);
        if(desk==null&&serverWork!=null&&serverWork.maid==m&&serverWork.combat.rescuing()
                &&!serverWork.setting){
            serverWork.combat.finish(false);
            serverWork.owned=false;
            m.getPersistentData().remove(LEASE);
        }
        if(desk!=null&&!desk.setting&&!desk.finished){
            desk.combat.finish(false);
            desk.override=true;
            desk.owned=false;
            m.getPersistentData().remove(LEASE);
            m.getPersistentData().putString(OVERRIDE,desk.job.id()+":"+desk.job.revision());
            desk.phase="manual";
        }
    }

    /** A saved task can tick before its owning host has reconnected. */
    public static void early(EntityMaid m){
        if(m.level().isClientSide()||!m.getPersistentData().contains(LEASE))return;
        var desk=current(m);
        if(serverWork!=null&&serverWork.maid==m&&serverWork.owned&&!serverWork.override)return;
        String expected=m.getPersistentData().getString(LEASE);
        m.getPersistentData().remove(LEASE);
        if(!expected.isEmpty()&&m.getTask().getUid().toString().equals(expected)){
            if(m.fishing!=null){m.fishing.discard();m.fishing=null;}
            if(m.isPassenger() && (MaidField.mode(m).equals("fishing")||MaidField.mode(m).equals("board_games")))m.stopRiding();
            m.setTask(TaskManager.getIdleTask());
        }
    }

    void receive(LocalWire link,String epoch,JsonObject answer,long now){
        if(!link.orders||!answer.has("work_version")){incoming=null;return;}
        seenAt=now;
        if(answer.has("work_received"))acknowledgments.add(answer.get("work_received").getAsString());
        incoming=answer.get("active").getAsBoolean()?MaidJob.read(link,epoch,answer.getAsJsonObject("work"),now):null;
    }

    void describe(JsonObject packet, LocalWire link){
        JsonObject s=snapshot;
        if(s!=null&&link.orders)packet.add("orders",s);
    }

    void disconnect(){incoming=null;}

    void end(){
        combat.finish(true);combat.forget();goods.forget();
        if(maid!=null && !maid.isRemoved())release();
        maid=null;player=null;job=null;incoming=null;scene=null;snapshot=null;
        acknowledgments.clear();saved.detach();
    }

    private void set(IMaidTask mode){
        setting=true;
        try{
            if(maid.getTask()!=mode)maid.setTask(mode);
        }finally{setting=false;}
    }

    private void leaveSeat(){
        if(maid.fishing!=null){maid.fishing.discard();maid.fishing=null;}
        if(maid.isPassenger() && (managed.equals("fishing") || managed.equals("board_games")))maid.stopRiding();
    }

    void release(){
        combat.abortArt();
        if(owned && !override && maid!=null&&!maid.isRemoved()){
            if(managed.equals(MaidField.mode(maid))){
                leaveSeat();
                maid.getBrain().eraseMemory(MemoryModuleType.ATTACK_TARGET);
                maid.getBrain().eraseMemory(MemoryModuleType.WALK_TARGET);
                maid.getNavigation().stop();
                set(TaskManager.getIdleTask());
            }
            maid.getPersistentData().remove(LEASE);
        }
        owned=false;
        managed="";
    }

    static boolean dismountForMotion(EntityMaid m){
        if(!m.isPassenger())return true;
        if(!MaidField.mode(m).equals("fishing")&&!MaidField.mode(m).equals("board_games"))return false;
        var desk=current(m);
        if(desk!=null)desk.release();
        if(m.isPassenger()){
            if(m.fishing!=null){m.fishing.discard();m.fishing=null;}
            m.stopRiding();m.setTask(TaskManager.getIdleTask());
        }
        return !m.isPassenger();
    }

    private void acquire(MaidJob next){
        combat.finish(true);combat.reset();goods.reset();
        boolean sameBoard=next!=null && next.mode().equals("board_games") && owned && !override
            && managed.equals("board_games") && WorkGoods.canStaySeated(maid,next);
        if(!sameBoard)release();
        usedArt="";
        job=next;finished=false;override=false;phase="starting";nextCheck=0;
        started=lastAction=maid.tickCount;
        if(next==null)return;
        amount=next.done()+saved.unseen(next);
        finished=next.goal()>0&&amount>=next.goal();
        var nbt=maid.getPersistentData();
        override=nbt.getString(OVERRIDE).equals(next.id()+":"+next.revision());
        if(!override)nbt.remove(OVERRIDE);
        if(override){phase="manual";return;}
        if(finished)return;
        if(maid.isPassenger() && !next.nativeId().equals(MaidField.mode(maid))){
            String old=MaidField.mode(maid);
            if(old.equals("fishing")||old.equals("board_games")){
                managed=old;leaveSeat();managed="";
            }
        }
    }

    boolean permitted(IMaidTask task){
        return task!=null && !task.isHidden(maid) && task.isEnable(maid) &&
            (task==TaskManager.getIdleTask()||!NeoForge.EVENT_BUS.post(new MaidTaskEnableEvent(task,maid)).isCanceled());
    }

    void take(IMaidTask task){
        String path=task.getUid().getPath();
        if(owned&&!managed.equals(path))release();
        set(task);
        owned=true;managed=path;
        maid.getPersistentData().putString(LEASE,task.getUid().toString());
    }

    private void waitFor(String reason){
        if(owned && !managed.equals("idle"))release();
        if(!owned && !override)take(TaskManager.getIdleTask());
        phase=reason;
    }

    void unmanaged(IMaidTask prior){if(permitted(prior))set(prior);}
    void resetCheck(){nextCheck=0;lastAction=maid.tickCount;}
    boolean overridden(){return override;}
    boolean rescuing(){return combat.rescuing();}
    public static boolean mayTarget(EntityMaid m,net.minecraft.world.entity.LivingEntity e){
        MaidWork w=serverWork;
        return w==null||w.maid!=m||w.combat.accept(e);
    }
    void suspendTarget(String reason){
        phase=reason;
        release();override=true;
    }
    void linkedCredit(MaidJob j,int n,String kind,String event){
        if(j.matches(job)){
            if(!active())return;
            earned(n,kind,event);
        } else if(maid!=null){
            saved.record(j,n,kind,false,event);
        }
    }
    boolean active(){
        MaidJob active=incoming;
        return !combat.rescuing()&&job!=null&&!override&&!finished&&owned
                && managed.equals(job.nativeId())&&job.matches(active)
                && System.nanoTime()<active.expires() && !saved.congested();
    }
    MaidJob order(){return job;}
    EntityMaid maid(){return maid;}
    ServerPlayer owner(){return player;}
    void phase(String value){phase=value;}
    int elapsed(){return maid.tickCount-lastAction;}

    void credit(int n,String kind){
        if(!active()||n<=0)return;
        earned(n,kind,null);
    }

    private void earned(int n,String kind,String event){
        saved.record(job,n,kind,false,event);
        amount+=n;phase="working";lastAction=maid.tickCount;
        if(kind.equals("bottle"))goods.reserve(n);
        if(job.goal()>0&&amount>=job.goal())finished=true;
    }

    private String prepare(IMaidTask task){
        if(job.mode().equals("rest"))return null;
        if(job.hunt()){
            return MaidField.equip(maid,s->s.getItem() instanceof net.minecraft.world.item.SwordItem
                    ||s.getItem() instanceof net.minecraft.world.item.AxeItem)?null:"tool";
        }
        if(job.mode().equals("equip")){
            if(job.gear().equals("auto")||job.gear().equals("specific"))return "absent";
            return MaidField.equip(maid,s->MaidField.specified(maid,s,job))?null:"absent";
        }
        if(job.wantsArt()){
            if(!MaidField.equip(maid,s->WorkEquipment.blade(s)&&
                    (job.gear().equals("auto")||MaidField.specified(maid,s,job))))return "blade";
            var art=WorkEquipment.facts(maid,maid.getMainHandItem());
            if(art==null||art.locked()||(!job.art().isBlank()&&!job.art().equals(art.name())))return "locked";
        }
        if(job.fight()&&!job.gear().equals("auto")&&!job.gear().equals("rare")){
            if(!MaidField.equip(maid,s->MaidField.specified(maid,s,job)))return "absent";
        }
        if(job.mode().equals("honey")){
            boolean bottle=job.result().equals("bottle");
            boolean comb=job.result().equals("comb");
            if(!bottle&&MaidField.equip(maid,s->s.canPerformAction(ItemAbilities.SHEARS_HARVEST)))return null;
            if(comb)return "shears";
            if(MaidField.count(maid,Items.GLASS_BOTTLE)==0)return "bottle";
            if(maid.getMainHandItem().canPerformAction(ItemAbilities.SHEARS_HARVEST)
                    &&!MaidField.equip(maid,s->s.is(Items.GLASS_BOTTLE)))return "full";
            return null;
        }
        if(job.mode().equals("feed_animal")){
            boolean[] weapon={false};
            maid.getMainHandItem().forEachModifier(net.minecraft.world.entity.EquipmentSlot.MAINHAND,
                (attribute, value) -> {
                    if (attribute.value()==net.minecraft.world.entity.ai.attributes.Attributes.ATTACK_DAMAGE.value()) weapon[0]=true;
                });
            if(weapon[0] && !TaskEquipUtil.putMainHandBack(maid))return "full";
            return null;
        }
        if(job.mode().equals("feed"))return goods.foodCheck();
        if(job.mode().equals("milk") && MaidField.count(maid,Items.BUCKET)==0)return "bucket";
        if(job.mode().equals("gun_attack")&&!job.permission()&&
                MaidField.item(maid.getOffhandItem()).startsWith("superbwarfare:")&&
                MaidField.item(maid.getOffhandItem()).contains("grenade"))return "approval";
        var result=task.onFunctionCallSwitch(maid);
        if(job.mode().equals("gun_attack")&&MaidField.gun(maid,maid.getMainHandItem())){
            var ammo=WorkEquipment.supplies(maid,maid.getMainHandItem());
            if(ammo!=null&&ammo.ready()<=0&&!ammo.spare())return "ammo";
        }
        if(result==FunctionCallSwitchResult.MISSING_REQUIRED_ITEM)
            return switch(job.mode()){
                case "torch"->"torch";case "shears"->"shears";case "milk"->"bucket";
                case "fishing"->"rod";case "extinguishing"->"extinguisher";
                default->"tool";
            };
        return null;
    }

    private void execute(){
        if(job==null||override)return;
        if(finished){phase="pending";release();return;}
        if(saved.congested()){waitFor("pending");return;}
        if(maid.guiOpening){phase="in_menu";return;}
        if(maid.isSleeping()){phase="sleeping";return;}
        if(maid.isMaidInSittingPose()&&!job.mode().equals("rest")&&!job.mode().equals("equip")){
            waitFor("sitting");return;
        }
        if(maid.tickCount<nextCheck)return;
        nextCheck=maid.tickCount+10;
        IMaidTask task=MaidField.find(job.nativeId());
        if(!permitted(task)){waitFor("disabled");return;}
        String reason=prepare(task);
        if(reason!=null){waitFor(reason);return;}
        if(!owned||!managed.equals(task.getUid().getPath()))take(task);
        if(job.mode().equals("rest")||job.mode().equals("equip")){
            credit(1,job.mode());return;
        }
        if(maid.getScheduleDetail()!=Activity.WORK&&!job.hunt()){
            phase="schedule";return;
        }
        if(job.mode().equals("fishing")&&maid.isPassenger()&&maid.fishing==null&&elapsed()>400)phase="water";
        else if(job.mode().equals("fishing")&&!maid.isPassenger()&&elapsed()>150)phase="seat";
        else if(job.mode().equals("board_games")&&!maid.isPassenger()&&elapsed()>180)phase="no_board";
        else if(job.mode().equals("torch")&&elapsed()>240)phase="light";
        else if(job.mode().equals("honey")&&elapsed()>220)phase="no_hive";
        else if((job.mode().equals("feed_animal")||job.mode().equals("milk")||job.mode().equals("shears"))&&elapsed()>300)phase="no_animal";
        else if(job.mode().equals("extinguishing")&&elapsed()>60)phase="no_fire";
        else if(java.util.Set.of("farm","melon","sugar_cane","cocoa").contains(job.mode())&&elapsed()>320)phase="no_crop";
        else if((job.mode().equals("grass")||job.mode().equals("snow"))&&elapsed()>320)phase="no_block";
        else phase="working";
    }

    void tick(LocalWire link,WineFoxLocal.Session session,WineFoxLocal.Target target,int enabled,boolean paused){
        EntityMaid m=target.maid();
        if(m==null||target.player()==null||!link.orders){end();return;}
        if(m!=maid){
            combat.forget();goods.forget();
            if(maid!=null&&!maid.isRemoved())release();
            job=null;maid=m;scene=null;
        }
        player=target.player();
        saved.bind(m,link.binding);
        for(String id;(id=acknowledgments.poll())!=null;)saved.accept(id);
        MaidJob next=incoming;
        if(next!=null&&!next.valid(link,session,enabled))next=null;
        if(!paused){
            if(job==null?next!=null:!job.matches(next)){
                acquire(next);
                scene=null;
            }
            boolean danger=combat.tick(enabled>=0 && System.nanoTime()-sessionContact()<1_000_000_000L);
            if(danger)phase="battle";
            if(!danger&&job!=null){
                if(next!=null)amount=Math.max(amount,next.done());
                execute();
                if(!finished&&active()&&job.fight())combat.focus();
            }
        }
        if(!paused)goods.tick();
        if(scene==null||m.tickCount-lastScene>=10){
            scene=MaidField.inspect(m,player);
            lastScene=m.tickCount;
        }
        JsonObject state=new JsonObject();
        for(var field:scene.entrySet())state.add(field.getKey(),field.getValue());
        state.addProperty("mode",MaidField.mode(maid));
        if(combat.rescuing())state.addProperty("rescue",combat.kind());
        if(job!=null){
            JsonObject r=new JsonObject();r.addProperty("id",job.id());
            r.addProperty("revision",job.revision());r.addProperty("phase",phase);
            if(job.mode().equals("board_games"))goods.describe(r);
            if(!usedArt.isEmpty())r.addProperty("actual",usedArt);
            if(!job.hunt()||override||!phase.equals("working"))state.add("report",r);
        }
        if(saved.first()!=null)state.add("proof",saved.first());
        snapshot=state;
    }
}
